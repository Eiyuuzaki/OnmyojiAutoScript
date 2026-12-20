# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import json
import re
import shutil
import threading
import time
import uuid
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from filelock import FileLock

from dev_tools.assets_extract import AssetsExtractor
from dev_tools.assets_test import detect_image_detail, detect_ocr_detail
from module.config.atomicwrites import atomic_write
from module.config.config import Config
from module.device.device import Device
from module.logger import logger
from module.server.config_manager import ConfigManager
from module.server.annotator_rule_schema import (
    default_list_meta,
    field_default,
    field_options,
    get_rule_types,
    get_schema_payload,
    merge_list_meta_with_defaults,
    merge_rule_with_defaults,
)

PROJECT_ROOT = Path.cwd().resolve()
TASKS_ROOT = (PROJECT_ROOT / "tasks").resolve()
ANNOTATOR_ROOT = (PROJECT_ROOT / "log" / "annotator").resolve()

ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
ALLOWED_RULE_TYPE = set(get_rule_types())
ALLOWED_OCR_MODE = set(field_options("ocr", "mode"))
ALLOWED_LIST_DIRECTION = set(field_options("list", "direction"))
ALLOWED_LIST_MODE = set(field_options("list", "type"))
ALLOWED_SWIPE_MODE = set(field_options("swipe", "mode"))
ALLOWED_IMAGE_METHOD = set(field_options("image", "method"))
ALLOWED_OCR_METHOD = set(field_options("ocr", "method"))
_RULE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
MAX_UPLOAD_IMAGE_BYTES = 16 * 1024 * 1024
MAX_UPLOAD_IMAGES_PER_REQUEST = 20

SESSION_IDLE_TIMEOUT_SECONDS = 10 * 60
SESSION_SWEEP_INTERVAL_SECONDS = 30
EMULATOR_CAPTURE_MAX_RETRIES = 3
EMULATOR_CAPTURE_RETRY_BACKOFF_SECONDS = 1.0


class AnnotatorError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class SessionImage:
    image_id: str
    path: Path
    source: str
    original_name: str
    created_at: float

    def to_dict(self, session_id: str) -> dict[str, Any]:
        url = f"/tool/annotator/api/images/{session_id}/{self.image_id}"
        return {
            "id": self.image_id,
            "name": self.original_name,
            "source": self.source,
            "created_at": self.created_at,
            "url": url,
            "thumb_url": url,
        }


class EmulatorCaptureSession:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.state = "stopped"
        self.config_name = ""
        self.frame_rate = 2
        self.error = ""
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._frame_lock = threading.Lock()
        # 启停串行化：stop→is_alive 检查→建线程非原子，无锁会泄漏旧采集线程
        self._lifecycle_lock = threading.Lock()
        self._latest_frame = None
        self._latest_jpeg: bytes | None = None
        self._updated_at = 0.0
        self._frame_seq = 0
        self._retry_count = 0
        self._max_retries = EMULATOR_CAPTURE_MAX_RETRIES
        self._last_error_at = 0.0

    def status(self) -> dict[str, Any]:
        with self._frame_lock:
            return {
                "state": self.state,
                "config_name": self.config_name,
                "frame_rate": self.frame_rate,
                "error": self.error,
                "updated_at": self._updated_at,
                "last_frame_at": self._updated_at,
                "retry_count": self._retry_count,
                "max_retries": self._max_retries,
                "last_error_at": self._last_error_at,
            }

    def start(self, config_name: str, frame_rate: int) -> int:
        with self._lifecycle_lock:
            return self._start_locked(config_name, frame_rate)

    def _start_locked(self, config_name: str, frame_rate: int) -> int:
        # 旧线程未退出时不允许启动下一代，避免双线程共同读写状态
        self._stop_locked(clear_error=True)
        if self._thread is not None and self._thread.is_alive():
            raise AnnotatorError("emulator_stop_timeout", "采集线程尚未退出，请稍后重试", 409)
        stop_event = threading.Event()
        with self._frame_lock:
            self._stop_event = stop_event
            self.config_name = config_name
            self.frame_rate = max(1, min(int(frame_rate), 10))
            self.state = "starting"
            self.error = ""
            self._updated_at = 0.0
            self._frame_seq = 0
            self._retry_count = 0
            self._last_error_at = 0.0
            self._latest_frame = None
            self._latest_jpeg = None
        thread = threading.Thread(
            target=self._run,
            args=(stop_event,),
            daemon=True,
            name=f"annotator_capture_{self.session_id}",
        )
        self._thread = thread
        try:
            thread.start()
        except Exception as e:
            stop_event.set()
            self._thread = None
            with self._frame_lock:
                self.state = "error"
                self.error = self._format_error_message(e)
                self._last_error_at = time.time()
            raise AnnotatorError("emulator_start_failed", "模拟器采集线程启动失败", 500) from e
        return self.frame_rate

    def stop(self, clear_error: bool = False) -> None:
        with self._lifecycle_lock:
            self._stop_locked(clear_error)

    def _stop_locked(self, clear_error: bool = False) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            if thread is threading.current_thread():
                logger.warning("[annotator] capture thread cannot join itself")
                return
            thread.join(timeout=2.5)
            if thread.is_alive():
                # 保留线程引用，start() 会据此拒绝启动下一代
                logger.warning("[annotator] capture thread still stopping")
                return
        self._thread = None
        with self._frame_lock:
            self.state = "stopped"
            self._retry_count = 0
            if clear_error:
                self.error = ""
                self._last_error_at = 0.0

    def _build_device(self, config: Config, interval: float) -> Device:
        device = Device(config=config)
        device.disable_stuck_detection()
        device.screenshot_interval_set(interval)
        logger.info(
            f"[annotator] emulator device ready, session={self.session_id}, "
            f"config={self.config_name}, interval={interval:.3f}"
        )
        return device

    @staticmethod
    def _release_device(device: Device | None) -> None:
        if device is None:
            return
        try:
            device.release_during_wait()
        except Exception:
            logger.exception("[annotator] emulator device release failed")

    @staticmethod
    def _format_error_message(error: Exception) -> str:
        text = str(error).strip()
        if text:
            return text
        return error.__class__.__name__

    def _mark_capture_failure(self, stage: str, error: Exception,
                              stop_event: threading.Event | None = None) -> tuple[bool, int, str]:
        message = self._format_error_message(error)
        event = stop_event if stop_event is not None else self._stop_event
        with self._frame_lock:
            # 旧代线程的失败不得覆盖新代状态
            if self._stop_event is not event:
                return False, self._retry_count, message
            self.error = message
            self._last_error_at = time.time()
            self._retry_count += 1
            attempt = self._retry_count
            should_retry = attempt <= self._max_retries and not event.is_set()
            self.state = "starting" if should_retry else "error"
        if should_retry:
            logger.warning(
                f"[annotator] emulator capture retry, session={self.session_id}, config={self.config_name}, "
                f"stage={stage}, attempt={attempt}/{self._max_retries}, error={message}"
            )
        else:
            logger.error(
                f"[annotator] emulator capture failed, session={self.session_id}, config={self.config_name}, "
                f"stage={stage}, attempt={attempt}/{self._max_retries}, error={message}"
            )
        return should_retry, attempt, message

    def _run(self, stop_event: threading.Event) -> None:
        device: Device | None = None
        interval = max(0.1, 1.0 / float(self.frame_rate))
        try:
            config = Config(config_name=self.config_name)
            while not stop_event.is_set():
                if device is None:
                    try:
                        device = self._build_device(config, interval)
                        with self._frame_lock:
                            if self._stop_event is stop_event:
                                self.state = "running"
                    except Exception as e:
                        should_retry, attempt, _ = self._mark_capture_failure("connect", e, stop_event)
                        if not should_retry:
                            break
                        if stop_event.wait(EMULATOR_CAPTURE_RETRY_BACKOFF_SECONDS * attempt):
                            break
                        continue

                try:
                    frame = device.screenshot()
                except Exception as e:
                    self._release_device(device)
                    device = None
                    should_retry, attempt, _ = self._mark_capture_failure("capture", e, stop_event)
                    if not should_retry:
                        break
                    if stop_event.wait(EMULATOR_CAPTURE_RETRY_BACKOFF_SECONDS * attempt):
                        break
                    continue

                try:
                    frame_bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
                    ok, buf = cv2.imencode(".jpg", frame_bgr)
                    if not ok or buf is None or buf.size == 0:
                        raise AnnotatorError("emulator_encode_failed", "模拟器画面编码失败", 500)
                except Exception as e:
                    should_retry, attempt, _ = self._mark_capture_failure("encode", e, stop_event)
                    if not should_retry:
                        break
                    if stop_event.wait(EMULATOR_CAPTURE_RETRY_BACKOFF_SECONDS * attempt):
                        break
                    continue

                with self._frame_lock:
                    if self._stop_event is stop_event:
                        self._latest_frame = frame_bgr.copy()
                        self._latest_jpeg = buf.tobytes()
                        self._updated_at = time.time()
                        self._frame_seq += 1
                        self._retry_count = 0
                        self.error = ""
                        self.state = "running"

                if stop_event.wait(interval):
                    break
        except Exception as e:
            with self._frame_lock:
                if self._stop_event is stop_event:
                    self.state = "error"
                    self._last_error_at = time.time()
                    self.error = f"模拟器采集线程异常退出: {self._format_error_message(e)}"
            logger.exception(
                f"[annotator] emulator capture loop crashed, session={self.session_id}, config={self.config_name}"
            )
        finally:
            self._release_device(device)
            with self._frame_lock:
                # 停止事件同时作为代次标识，旧线程不得覆盖新代状态
                if self._stop_event is stop_event and self.state != "error":
                    self.state = "stopped"

    def latest_jpeg(self) -> bytes | None:
        with self._frame_lock:
            if self.state != "running" or self._latest_jpeg is None:
                return None
            return bytes(self._latest_jpeg)

    def latest_jpeg_if_newer(self, last_seq: int) -> tuple[bytes | None, int]:
        with self._frame_lock:
            if self.state != "running" or self._latest_jpeg is None:
                return None, last_seq
            if self._frame_seq <= last_seq:
                return None, self._frame_seq
            return bytes(self._latest_jpeg), self._frame_seq

    def capture_latest_frame(self, output_file: Path) -> None:
        with self._frame_lock:
            state = self.state
            error = self.error
            frame = None if self._latest_frame is None else self._latest_frame.copy()

        if state != "running":
            if state == "error":
                raise AnnotatorError("emulator_error", f"模拟器画面不可用: {error or 'unknown'}", 409)
            if state == "starting":
                raise AnnotatorError("emulator_starting", "模拟器画面尚未就绪，请稍后重试", 409)
            raise AnnotatorError("emulator_not_running", "模拟器画面未启动", 409)

        if frame is None:
            raise AnnotatorError("no_frame", "当前没有可用帧，无法截图", 400)

        ok = cv2.imwrite(str(output_file), frame)
        if not ok:
            raise AnnotatorError("capture_failed", "保存截图失败", 500)


class AnnotatorSession:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.root = ANNOTATOR_ROOT / session_id
        self.upload_dir = self.root / "uploads"
        self.capture_dir = self.root / "captures"
        self.root.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        self.images: dict[str, SessionImage] = {}
        self.image_order: list[str] = []
        self.current_image_id: str | None = None
        self.lock = threading.Lock()
        self.capture_session = EmulatorCaptureSession(session_id)
        self.last_active_at = time.time()

    def touch(self) -> float:
        now = time.time()
        with self.lock:
            self.last_active_at = now
        return now

    def get_last_active_at(self) -> float:
        with self.lock:
            return self.last_active_at

    def get_image(self, image_id: str) -> SessionImage | None:
        with self.lock:
            return self.images.get(image_id)

    def shutdown(self) -> None:
        self.capture_session.stop(clear_error=True)

    def add_image(self, image_file: Path, source: str, original_name: str) -> SessionImage:
        image_id = uuid.uuid4().hex
        image = SessionImage(
            image_id=image_id,
            path=image_file,
            source=source,
            original_name=original_name,
            created_at=time.time(),
        )
        with self.lock:
            self.images[image_id] = image
            self.image_order.append(image_id)
            self.current_image_id = image_id
            self.last_active_at = time.time()
        return image

    def remove_image(self, image_id: str) -> bool:
        return self.remove_images([image_id]) == 1

    def remove_images(self, image_ids: list[str]) -> int:
        # 批量删除只持锁一次；文件删除成功后才移除记录，失败保留供重试
        with self.lock:
            removed_ids: set[str] = set()
            for image_id in image_ids:
                if image_id in removed_ids:
                    continue
                image = self.images.get(image_id)
                if image is None:
                    continue
                try:
                    image.path.unlink(missing_ok=True)
                except Exception:
                    logger.exception(f"[annotator] remove image file failed: {image.path}")
                    continue
                self.images.pop(image_id)
                removed_ids.add(image_id)

            if removed_ids:
                self.image_order = [x for x in self.image_order if x not in removed_ids]
                if self.current_image_id in removed_ids:
                    self.current_image_id = self.image_order[-1] if self.image_order else None
                self.last_active_at = time.time()
            return len(removed_ids)

    def clear_images(self) -> int:
        with self.lock:
            image_ids = list(self.image_order)
        return self.remove_images(image_ids)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            images = [self.images[i].to_dict(self.session_id) for i in self.image_order if i in self.images]
            return {
                "session_id": self.session_id,
                "current_image_id": self.current_image_id,
                "updated_at": self.last_active_at,
                "images": images,
                "emulator": self.capture_session.status(),
            }


class AnnotatorManager:
    def __init__(self) -> None:
        self._sessions: dict[str, AnnotatorSession] = {}
        self._lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._last_cleanup_at = 0.0
        self._session_idle_timeout = SESSION_IDLE_TIMEOUT_SECONDS
        self._session_sweep_interval = SESSION_SWEEP_INTERVAL_SECONDS
        self._cleanup_stop = threading.Event()
        self._cleanup_thread = threading.Thread(
            target=self._session_cleanup_loop,
            daemon=True,
            name="annotator_session_cleanup",
        )
        ANNOTATOR_ROOT.mkdir(parents=True, exist_ok=True)
        self._cleanup_thread.start()

    def shutdown(self) -> None:
        self._cleanup_stop.set()
        with self._lock:
            session_ids = list(self._sessions.keys())
        for session_id in session_ids:
            try:
                self.close_session(session_id, reason="shutdown")
            except Exception:
                logger.exception(f"[annotator] shutdown close failed, session={session_id}")
        if self._cleanup_thread.is_alive() and self._cleanup_thread is not threading.current_thread():
            self._cleanup_thread.join(timeout=2.0)

    def _session_cleanup_loop(self) -> None:
        while not self._cleanup_stop.wait(self._session_sweep_interval):
            try:
                self._cleanup_expired_sessions(force=True)
            except Exception:
                logger.exception("[annotator] cleanup loop failed")

    def _cleanup_expired_sessions(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_cleanup_at < self._session_sweep_interval:
            return

        with self._cleanup_lock:
            now = time.time()
            if not force and now - self._last_cleanup_at < self._session_sweep_interval:
                return
            self._last_cleanup_at = now

            expired: list[str] = []
            with self._lock:
                for session_id, session in self._sessions.items():
                    idle_seconds = now - session.get_last_active_at()
                    if idle_seconds >= self._session_idle_timeout:
                        expired.append(session_id)

        for session_id in expired:
            # 关闭前复查活跃时间，避免误删收集后被重新访问的会话
            self.close_session(session_id, reason="timeout",
                               only_if_idle_timeout=self._session_idle_timeout)

    @staticmethod
    def index_file() -> Path:
        return Path(__file__).resolve().parent / "web" / "annotator" / "index.html"

    @staticmethod
    def static_dir() -> Path:
        return Path(__file__).resolve().parent / "web" / "annotator"

    def _cleanup_session_dir_path(self, session_id: str, target: Path, reason: str) -> bool:
        target = target.resolve()
        self._ensure_within_root(target, ANNOTATOR_ROOT)
        if target == ANNOTATOR_ROOT:
            raise AnnotatorError("invalid_path", "会话目录无效", 500)

        if not target.exists():
            return False

        if not target.is_dir():
            logger.warning(
                f"[annotator] skip non-dir session cleanup, session={session_id}, reason={reason}, target={target}"
            )
            return False

        shutil.rmtree(target)
        logger.info(f"[annotator] session dir removed, session={session_id}, reason={reason}, dir={target}")
        return True

    def _cleanup_session_dir(self, session: AnnotatorSession, reason: str) -> bool:
        return self._cleanup_session_dir_path(session.session_id, session.root, reason)

    def _cleanup_foreign_session_dirs(self, keep_session_id: str, reason: str) -> int:
        removed = 0
        if not ANNOTATOR_ROOT.exists():
            return removed

        for target in ANNOTATOR_ROOT.iterdir():
            if target.name == keep_session_id:
                continue
            try:
                if self._cleanup_session_dir_path(target.name, target, reason):
                    removed += 1
            except Exception:
                logger.exception(
                    f"[annotator] foreign session dir cleanup failed, session={target.name}, reason={reason}"
                )
        return removed

    def _replace_active_sessions(self, session: AnnotatorSession, reason: str) -> int:
        with self._lock:
            replaced_sessions = [
                (session_id, existing)
                for session_id, existing in self._sessions.items()
                if session_id != session.session_id
            ]
            self._sessions = {session.session_id: session}

        for session_id, existing in replaced_sessions:
            try:
                existing.shutdown()
            except Exception:
                logger.exception(
                    f"[annotator] old session shutdown failed, session={session_id}, reason={reason}"
                )
            try:
                self._cleanup_session_dir(existing, reason)
            except Exception:
                logger.exception(
                    f"[annotator] old session dir cleanup failed, session={session_id}, reason={reason}"
                )
        return len(replaced_sessions)

    def close_session(self, session_id: str, reason: str = "manual", raise_if_missing: bool = False,
                      only_if_idle_timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None and only_if_idle_timeout is not None:
                # 与移除在同一锁内复查，收集后被 touch 的会话不关闭
                if time.time() - session.get_last_active_at() < only_if_idle_timeout:
                    return {
                        "session_id": session_id,
                        "closed": False,
                        "reason": reason,
                        "dir_removed": False,
                    }
            session = self._sessions.pop(session_id, None)

        if session is None:
            if raise_if_missing:
                raise AnnotatorError("invalid_session", f"会话不存在: {session_id}", 404)
            return {
                "session_id": session_id,
                "closed": False,
                "reason": reason,
                "dir_removed": False,
            }

        session.shutdown()

        dir_removed = False
        try:
            dir_removed = self._cleanup_session_dir(session, reason)
        except Exception:
            logger.exception(f"[annotator] session dir cleanup failed, session={session_id}, reason={reason}")

        logger.info(
            f"[annotator] session closed, session={session_id}, reason={reason}, dir_removed={dir_removed}"
        )
        return {
            "session_id": session_id,
            "closed": True,
            "reason": reason,
            "dir_removed": dir_removed,
        }

    def create_session(self) -> dict[str, Any]:
        self._cleanup_expired_sessions()
        with self._cleanup_lock:
            session_id = uuid.uuid4().hex
            session = AnnotatorSession(session_id)
            replace_reason = f"replaced_by:{session_id}"
            replaced_count = self._replace_active_sessions(session, replace_reason)
            orphan_removed = self._cleanup_foreign_session_dirs(
                keep_session_id=session_id,
                reason=f"create_session:{session_id}",
            )
        logger.info(
            f"[annotator] session created, session={session_id}, "
            f"replaced_sessions={replaced_count}, removed_other_dirs={orphan_removed}"
        )
        return session.snapshot()

    def _get_session(self, session_id: str) -> AnnotatorSession:
        self._cleanup_expired_sessions()
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise AnnotatorError("invalid_session", f"会话不存在: {session_id}", 404)
        session.touch()
        return session

    def get_session_snapshot(self, session_id: str) -> dict[str, Any]:
        return self._get_session(session_id).snapshot()

    @staticmethod
    def _safe_stem(filename: str) -> str:
        stem = Path(filename).stem.strip()
        stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", stem)
        return stem or "image"

    def save_uploaded_images_base64(self, session_id: str, images_payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(images_payload) > 20:
            raise AnnotatorError("too_many_images", "单次最多上传 20 张图片", 413)
        session = self._get_session(session_id)
        if len(images_payload) > MAX_UPLOAD_IMAGES_PER_REQUEST:
            raise AnnotatorError("too_many_images", f"单次最多上传 {MAX_UPLOAD_IMAGES_PER_REQUEST} 张图片", 400)
        results: list[dict[str, Any]] = []
        added_image_ids: list[str] = []
        try:
            results = self._save_uploaded_images_base64(session, session_id, images_payload, added_image_ids)
        except Exception as e:
            # 批量部分成功回滚：已入会话的图片与文件一并撤销，不留半截状态
            removed = session.remove_images(added_image_ids) if added_image_ids else 0
            if isinstance(e, AnnotatorError):
                raise AnnotatorError(e.code, f"{e.message}；已回滚会话图片 {removed} 张", e.status_code) from e
            raise AnnotatorError("upload_failed", f"图片上传失败；已回滚会话图片 {removed} 张", 400) from e
        if not results:
            raise AnnotatorError("empty_upload", "未上传有效图片", 400)
        logger.info(f"[annotator] upload images, session={session_id}, count={len(results)}")
        return results

    def _save_uploaded_images_base64(self, session, session_id: str, images_payload: list[dict[str, Any]], added_image_ids: list[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for payload in images_payload:
            filename = str(payload.get("name", "")).strip()
            content_base64 = str(payload.get("content_base64", "")).strip()
            if not filename:
                continue
            if not content_base64:
                continue
            suffix = Path(filename).suffix.lower()
            if not suffix:
                suffix = ".png"
            if suffix not in ALLOWED_IMAGE_EXT:
                raise AnnotatorError("invalid_image_ext", f"不支持的图片类型: {suffix}", 400)
            image_name = f"{uuid.uuid4().hex}_{self._safe_stem(filename)}{suffix}"
            target = session.upload_dir / image_name
            if "," in content_base64:
                content_base64 = content_base64.split(",", 1)[1]
            # Base64 编码后长度约为原字节 4/3，解码前即限制以防 OOM。
            if len(content_base64) > (MAX_UPLOAD_IMAGE_BYTES * 4 // 3) + 16:
                raise AnnotatorError("image_too_large", f"图片超过大小上限: {filename}", 413)
            try:
                content = base64.b64decode(content_base64, validate=True)
            except Exception as e:
                raise AnnotatorError("invalid_image_data", f"图片编码解析失败: {filename}", 400) from e
            if len(content) > MAX_UPLOAD_IMAGE_BYTES:
                raise AnnotatorError("image_too_large", f"图片超过大小上限: {filename}", 413)
            if not content:
                raise AnnotatorError("invalid_image_data", f"图片内容为空: {filename}", 400)
            decoded = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is None or decoded.size == 0:
                raise AnnotatorError("invalid_image_data", f"图片内容无效: {filename}", 400)
            # 压缩图解码后内存放大显著：落盘前按总像素封顶
            if decoded.shape[0] * decoded.shape[1] > 40_000_000:
                raise AnnotatorError("image_too_large", f"图片像素不能超过 4000 万: {filename}", 413)
            try:
                target.write_bytes(content)
            except Exception as e:
                try:
                    target.unlink(missing_ok=True)
                except Exception:
                    logger.exception(f"[annotator] cleanup upload failed: {target}")
                raise AnnotatorError("upload_failed", f"图片保存失败: {filename}", 400) from e
            image = session.add_image(target, "upload", filename)
            added_image_ids.append(image.image_id)
            results.append(image.to_dict(session_id))
        return results

    def list_images(self, session_id: str) -> list[dict[str, Any]]:
        session = self._get_session(session_id)
        return session.snapshot()["images"]

    def get_image_file(self, session_id: str, image_id: str) -> Path:
        session = self._get_session(session_id)
        image = session.get_image(image_id)
        if image is None:
            raise AnnotatorError("image_not_found", f"图片不存在: {image_id}", 404)
        if not image.path.is_file():
            raise AnnotatorError("image_not_found", "源图片文件不存在", 404)
        return image.path

    def delete_image(self, session_id: str, image_id: str) -> dict[str, Any]:
        session = self._get_session(session_id)
        removed = session.remove_image(image_id)
        if not removed:
            raise AnnotatorError("image_not_found", f"图片不存在: {image_id}", 404)
        logger.info(f"[annotator] image removed, session={session_id}, image={image_id}")
        return session.snapshot()

    def delete_images(self, session_id: str, image_ids: list[str]) -> dict[str, Any]:
        if not image_ids:
            raise AnnotatorError("empty_image_ids", "image_ids 不能为空", 400)
        session = self._get_session(session_id)
        removed = session.remove_images(image_ids)
        logger.info(f"[annotator] images removed, session={session_id}, removed={removed}")
        return {"removed_count": removed, "session": session.snapshot()}

    def clear_images(self, session_id: str) -> dict[str, Any]:
        session = self._get_session(session_id)
        removed = session.clear_images()
        logger.info(f"[annotator] images cleared, session={session_id}, removed={removed}")
        return {"removed_count": removed, "session": session.snapshot()}

    @staticmethod
    def list_task_names() -> list[str]:
        tasks = []
        for d in TASKS_ROOT.iterdir():
            if not d.is_dir():
                continue
            if d.name.startswith("__"):
                continue
            tasks.append(d.name)
        return sorted(tasks)

    def list_configs(self) -> list[str]:
        return ConfigManager.all_script_files()

    @staticmethod
    def rule_schema() -> dict[str, Any]:
        return get_schema_payload()

    def start_emulator(self, session_id: str, config_name: str, frame_rate: int) -> dict[str, Any]:
        session = self._get_session(session_id)
        if config_name not in self.list_configs():
            raise AnnotatorError("invalid_config", f"配置不存在: {config_name}", 400)
        applied_rate = session.capture_session.start(config_name, frame_rate)
        logger.info(
            f"[annotator] emulator start, session={session_id}, config={config_name}, frame_rate={applied_rate}"
        )
        return session.capture_session.status()

    def stop_emulator(self, session_id: str) -> dict[str, Any]:
        session = self._get_session(session_id)
        session.capture_session.stop(clear_error=True)
        logger.info(f"[annotator] emulator stop, session={session_id}")
        return session.capture_session.status()

    def emulator_status(self, session_id: str) -> dict[str, Any]:
        session = self._get_session(session_id)
        return session.capture_session.status()

    def latest_emulator_frame(self, session_id: str) -> bytes | None:
        session = self._get_session(session_id)
        return session.capture_session.latest_jpeg()

    def latest_emulator_frame_if_newer(self, session_id: str, last_seq: int) -> tuple[bytes | None, int]:
        session = self._get_session(session_id)
        return session.capture_session.latest_jpeg_if_newer(last_seq)

    def capture_from_emulator(self, session_id: str) -> dict[str, Any]:
        session = self._get_session(session_id)
        target = session.capture_dir / f"capture_{uuid.uuid4().hex}.png"
        session.capture_session.capture_latest_frame(target)
        image = session.add_image(target, "capture", target.name)
        logger.info(f"[annotator] capture frame, session={session_id}, target={target}")
        return image.to_dict(session_id)

    @staticmethod
    def _format_roi_number(value: float) -> str:
        rounded = round(value)
        if abs(value - rounded) < 1e-6:
            return str(int(rounded))
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return text or "0"

    @staticmethod
    def _parse_roi(value: str) -> str:
        if not isinstance(value, str):
            raise AnnotatorError("invalid_roi", "ROI 必须是字符串", 400)
        parts = [p.strip() for p in value.split(",")]
        if len(parts) != 4:
            raise AnnotatorError("invalid_roi", "ROI 必须是 x,y,w,h", 400)
        try:
            x, y, w, h = [float(p) for p in parts]
        except ValueError as e:
            raise AnnotatorError("invalid_roi", "ROI 必须是数字", 400) from e
        if not all(np.isfinite(v) for v in (x, y, w, h)):
            raise AnnotatorError("invalid_roi", "ROI 必须为有限数值", 400)
        if w <= 0 or h <= 0:
            raise AnnotatorError("invalid_roi", "ROI 的宽高必须大于 0", 400)
        return ",".join(
            [
                AnnotatorManager._format_roi_number(x),
                AnnotatorManager._format_roi_number(y),
                AnnotatorManager._format_roi_number(w),
                AnnotatorManager._format_roi_number(h),
            ]
        )

    @staticmethod
    def _validate_rule_identifier(value: Any, field: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise AnnotatorError("invalid_rule", f"{field} 不能为空", 400)
        if not _RULE_IDENTIFIER_RE.fullmatch(text):
            raise AnnotatorError("invalid_rule", f"{field} 只能包含字母、数字和下划线", 400)
        return text

    @staticmethod
    def _sanitize_description(value: Any) -> str:
        text = str(value or "").replace("\r", " ").replace("\n", " ").replace("\u2028", " ").replace("\u2029", " ")
        return text.strip()

    @staticmethod
    def _parse_threshold(value: Any, label: str = "threshold") -> float:
        try:
            threshold = float(value)
        except (TypeError, ValueError, OverflowError) as e:
            raise AnnotatorError("invalid_rule", f"{label} 非法", 400) from e
        if not bool(np.isfinite(threshold)) or not 0 <= threshold <= 1:
            raise AnnotatorError("invalid_rule", f"{label} 必须是 0-1 范围内的有限数字", 400)
        return threshold

    def _normalize_image_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, rule in enumerate(rules):
            item_name = self._validate_rule_identifier(rule.get("itemName", ""), f"第 {index + 1} 条规则 itemName")
            image_name = str(rule.get("imageName", "")).strip() or f"{item_name}.png"
            if Path(image_name).is_absolute() or ".." in Path(image_name).parts or any(c in "\r\n\"'\\:" for c in image_name):
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 imageName 非法", 400)
            threshold_value = rule.get("threshold", 0.8)
            try:
                threshold = float(threshold_value)
            except (TypeError, ValueError) as e:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 threshold 非法", 400) from e
            if not np.isfinite(threshold) or threshold < 0 or threshold > 1:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 threshold 必须在 0-1", 400)
            method = str(rule.get("method", field_default("image", "method", "Template matching"))).strip() or field_default("image", "method", "Template matching")
            if ALLOWED_IMAGE_METHOD and method not in ALLOWED_IMAGE_METHOD:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 method 不支持: {method}", 400)
            normalized.append(
                {
                    "itemName": item_name,
                    "imageName": image_name,
                    "roiFront": self._parse_roi(str(rule.get("roiFront", ""))),
                    "roiBack": self._parse_roi(str(rule.get("roiBack", ""))),
                    "method": method,
                    "threshold": threshold,
                    "description": self._sanitize_description(rule.get("description", "")),
                }
            )
        return normalized

    def _normalize_ocr_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, rule in enumerate(rules):
            item_name = self._validate_rule_identifier(rule.get("itemName", ""), f"第 {index + 1} 条规则 itemName")
            mode = str(rule.get("mode", field_default("ocr", "mode", "Single"))).strip() or field_default("ocr", "mode", "Single")
            if mode not in ALLOWED_OCR_MODE:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 mode 不支持: {mode}", 400)
            method = str(rule.get("method", field_default("ocr", "method", "Default"))).strip() or field_default("ocr", "method", "Default")
            if ALLOWED_OCR_METHOD and method not in ALLOWED_OCR_METHOD:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则 method 不支持: {method}", 400)
            normalized.append(
                {
                    "itemName": item_name,
                    "roiFront": self._parse_roi(str(rule.get("roiFront", ""))),
                    "roiBack": self._parse_roi(str(rule.get("roiBack", ""))),
                    "mode": mode,
                    "method": method,
                    "keyword": str(rule.get("keyword", "")).strip(),
                    "description": self._sanitize_description(rule.get("description", "")),
                }
            )
        return normalized

    def _normalize_click_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, rule in enumerate(rules):
            item_name = self._validate_rule_identifier(rule.get("itemName", ""), f"第 {index + 1} 条点击规则 itemName")
            normalized.append(
                {
                    "itemName": item_name,
                    "roiFront": self._parse_roi(str(rule.get("roiFront", ""))),
                    "roiBack": self._parse_roi(str(rule.get("roiBack", ""))),
                    "description": self._sanitize_description(rule.get("description", "")),
                }
            )
        return normalized

    def _normalize_swipe_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, rule in enumerate(rules):
            item_name = self._validate_rule_identifier(rule.get("itemName", ""), f"第 {index + 1} 条滑动规则 itemName")
            mode = str(rule.get("mode", field_default("swipe", "mode", "default"))).strip() or field_default("swipe", "mode", "default")
            if mode not in ALLOWED_SWIPE_MODE:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条滑动规则 mode 不支持: {mode}", 400)
            normalized.append(
                {
                    "itemName": item_name,
                    "roiFront": self._parse_roi(str(rule.get("roiFront", ""))),
                    "roiBack": self._parse_roi(str(rule.get("roiBack", ""))),
                    "mode": mode,
                    "description": self._sanitize_description(rule.get("description", "")),
                }
            )
        return normalized

    def _normalize_long_click_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, rule in enumerate(rules):
            item_name = self._validate_rule_identifier(rule.get("itemName", ""), f"第 {index + 1} 条长按规则 itemName")
            try:
                duration = int(rule.get("duration", field_default("long_click", "duration", 1000)))
            except (TypeError, ValueError) as e:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条长按规则 duration 非法", 400) from e
            if duration <= 0:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条长按规则 duration 必须大于 0", 400)
            normalized.append(
                {
                    "itemName": item_name,
                    "roiFront": self._parse_roi(str(rule.get("roiFront", ""))),
                    "roiBack": self._parse_roi(str(rule.get("roiBack", ""))),
                    "duration": duration,
                    "description": self._sanitize_description(rule.get("description", "")),
                }
            )
        return normalized

    def _normalize_list_rules(self, rules: list[dict[str, Any]], list_meta: dict[str, Any] | None) -> dict[str, Any]:
        if not list_meta:
            raise AnnotatorError("invalid_rule", "list 规则缺少 list_meta", 400)

        list_name = self._validate_rule_identifier(list_meta.get("name", ""), "list_meta.name")

        direction = str(list_meta.get("direction", field_default("list", "direction", "vertical"))).strip() or field_default("list", "direction", "vertical")
        if direction not in ALLOWED_LIST_DIRECTION:
            raise AnnotatorError("invalid_rule", f"list_meta.direction 不支持: {direction}", 400)

        list_type = str(list_meta.get("type", field_default("list", "type", "image"))).strip() or field_default("list", "type", "image")
        if list_type not in ALLOWED_LIST_MODE:
            raise AnnotatorError("invalid_rule", f"list_meta.type 不支持: {list_type}", 400)

        roi_back = self._parse_roi(str(list_meta.get("roiBack", "")))

        normalized_items = []
        for index, item in enumerate(rules):
            item_name = str(item.get("itemName", "")).strip()
            if not item_name:
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条 list 项缺少 itemName", 400)
            normalized_items.append(
                {
                    "itemName": item_name,
                    "roiFront": self._parse_roi(str(item.get("roiFront", ""))),
                }
            )

        return {
            "name": list_name,
            "direction": direction,
            "type": list_type,
            "roiBack": roi_back,
            "description": self._sanitize_description(list_meta.get("description", "")),
            "list": normalized_items,
        }

    @staticmethod
    def _ensure_within_root(path: Path, root: Path) -> None:
        try:
            path.relative_to(root)
        except ValueError as e:
            raise AnnotatorError("invalid_path", "目标路径不在允许目录内", 400) from e

    @staticmethod
    def _resolve_task_root(task_name: str) -> Path:
        task_root = (TASKS_ROOT / task_name).resolve()
        AnnotatorManager._ensure_within_root(task_root, TASKS_ROOT)
        if not task_root.exists() or not task_root.is_dir():
            raise AnnotatorError("invalid_task", f"任务目录不存在: {task_name}", 404)
        return task_root

    @staticmethod
    def _resolve_tasks_subdir(rel_dir: str) -> Path:
        rel = Path(str(rel_dir or "").strip().replace("\\", "/"))
        if rel.is_absolute():
            raise AnnotatorError("invalid_path", "目录路径必须是相对路径", 400)
        base = (TASKS_ROOT / rel).resolve()
        AnnotatorManager._ensure_within_root(base, TASKS_ROOT)
        if not base.exists() or not base.is_dir():
            raise AnnotatorError("invalid_path", f"目录不存在: {rel.as_posix()}", 404)
        return base

    @staticmethod
    def _resolve_json_path(task_name: str, json_relpath: str) -> tuple[Path, Path]:
        task_root = AnnotatorManager._resolve_task_root(task_name)
        rel = Path(str(json_relpath).replace("\\", "/"))
        if rel.is_absolute():
            raise AnnotatorError("invalid_path", "json_relpath 必须是相对路径", 400)
        target_json = (task_root / rel).resolve()
        AnnotatorManager._ensure_within_root(target_json, task_root)
        if target_json.suffix.lower() != ".json":
            raise AnnotatorError("invalid_path", "目标文件必须是 .json", 400)
        return task_root, target_json

    @staticmethod
    def _resolve_assets_extract_target(task_root: Path, target_json: Path) -> tuple[Path, Path]:
        task_root = task_root.resolve()
        target_json = target_json.resolve()
        AnnotatorManager._ensure_within_root(target_json, task_root)

        if task_root.name != "Component":
            return task_root, task_root / "assets.py"

        rel_parts = target_json.relative_to(task_root).parts
        if len(rel_parts) < 2:
            raise AnnotatorError(
                "invalid_component_task",
                "Component 目录下的规则文件必须位于具体组件子任务目录中",
                400,
            )

        component_name = rel_parts[0]
        extract_root = (task_root / component_name).resolve()
        AnnotatorManager._ensure_within_root(extract_root, task_root)
        if not extract_root.exists() or not extract_root.is_dir():
            raise AnnotatorError(
                "invalid_component_task",
                f"Component 子任务目录不存在: {component_name}",
                404,
            )
        return extract_root, extract_root / "assets.py"

    @staticmethod
    def list_task_json_files(task_name: str) -> list[str]:
        task_root = AnnotatorManager._resolve_task_root(task_name)
        result = []
        for p in task_root.rglob("*.json"):
            if p.is_file():
                result.append(str(p.relative_to(task_root).as_posix()))
        return sorted(result)

    @staticmethod
    def list_rule_source(rel_dir: str = "") -> dict[str, Any]:
        base = AnnotatorManager._resolve_tasks_subdir(rel_dir)
        directories: list[str] = []
        json_files: list[str] = []
        for item in sorted(base.iterdir(), key=lambda x: x.name.lower()):
            if item.is_dir():
                if item.name.startswith("__"):
                    continue
                directories.append(item.name)
            elif item.is_file() and item.suffix.lower() == ".json":
                json_files.append(item.name)

        base_rel = ""
        if base != TASKS_ROOT:
            base_rel = str(base.relative_to(TASKS_ROOT).as_posix())

        return {
            "base_dir": base_rel,
            "directories": directories,
            "json_files": json_files,
        }

    @staticmethod
    def create_rule_json(rel_dir: str, file_name: str) -> dict[str, Any]:
        base = AnnotatorManager._resolve_tasks_subdir(rel_dir)
        name = str(file_name or "").strip()
        if not name:
            raise AnnotatorError("invalid_name", "文件名不能为空", 400)
        if "/" in name or "\\" in name:
            raise AnnotatorError("invalid_name", "文件名不能包含路径分隔符", 400)
        if not name.lower().endswith(".json"):
            name = f"{name}.json"
        target = (base / name).resolve()
        AnnotatorManager._ensure_within_root(target, TASKS_ROOT)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 独占创建，避免检查后被其他请求创建并覆盖
            with target.open("x", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False, indent=2)
        except FileExistsError as e:
            raise AnnotatorError("file_exists", f"文件已存在: {name}", 409) from e
        except OSError as e:
            raise AnnotatorError("create_json_failed", f"创建 JSON 文件失败: {name}", 500) from e
        return {"file": str(target.relative_to(TASKS_ROOT).as_posix())}

    @staticmethod
    def delete_rule_json(rel_dir: str, file_name: str) -> dict[str, Any]:
        base = AnnotatorManager._resolve_tasks_subdir(rel_dir)
        name = str(file_name or "").strip()
        if not name:
            raise AnnotatorError("invalid_name", "文件名不能为空", 400)
        if "/" in name or "\\" in name:
            raise AnnotatorError("invalid_name", "文件名不能包含路径分隔符", 400)
        target = (base / name).resolve()
        AnnotatorManager._ensure_within_root(target, TASKS_ROOT)
        if target.suffix.lower() != ".json":
            raise AnnotatorError("invalid_name", "仅支持删除 .json 文件", 400)
        if not target.exists():
            raise AnnotatorError("json_not_found", f"JSON 文件不存在: {name}", 404)
        target.unlink()
        return {"file": str(target.relative_to(TASKS_ROOT).as_posix())}

    @staticmethod
    def _detect_rule_type(data: Any) -> str:
        if isinstance(data, dict) and "list" in data and "name" in data:
            return "list"
        if isinstance(data, list) and data:
            item = data[0]
            if not isinstance(item, dict):
                return "unknown"
            if "imageName" in item:
                return "image"
            if "keyword" in item:
                return "ocr"
            if "duration" in item:
                return "long_click"
            if "mode" in item:
                return "swipe"
            return "click"
        return "unknown"

    @staticmethod
    def load_rule_file(task_name: str, json_relpath: str) -> dict[str, Any]:
        task_root, target_json = AnnotatorManager._resolve_json_path(task_name, json_relpath)
        if not target_json.exists():
            raise AnnotatorError("json_not_found", f"JSON 文件不存在: {json_relpath}", 404)

        with open(target_json, "r", encoding="utf-8") as f:
            data = json.load(f)

        rule_type = AnnotatorManager._detect_rule_type(data)

        list_meta = None
        rules: list[dict[str, Any]] = []

        if rule_type == "list":
            list_meta = {
                "name": str(data.get("name", field_default("list", "name", "list_name"))),
                "direction": str(data.get("direction", field_default("list", "direction", "vertical"))),
                "type": str(data.get("type", field_default("list", "type", "image"))),
                "roiBack": str(data.get("roiBack", default_list_meta().get("roiBack", "0,0,100,100"))),
                "description": str(data.get("description", field_default("list", "description", ""))),
            }
            for item in data.get("list", []):
                if not isinstance(item, dict):
                    continue
                rules.append(
                    {
                        "itemName": str(item.get("itemName", "")),
                        "roiFront": str(item.get("roiFront", "0,0,100,100")),
                    }
                )
        elif isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                if rule_type == "image":
                    rules.append(
                        {
                            "itemName": str(item.get("itemName", "")),
                            "imageName": str(item.get("imageName", "")),
                            "roiFront": str(item.get("roiFront", "0,0,100,100")),
                            "roiBack": str(item.get("roiBack", "0,0,100,100")),
                            "method": str(item.get("method", "Template matching")),
                            "threshold": float(item.get("threshold", 0.8)),
                            "description": str(item.get("description", "")),
                        }
                    )
                elif rule_type == "ocr":
                    rules.append(
                        {
                            "itemName": str(item.get("itemName", "")),
                            "roiFront": str(item.get("roiFront", "0,0,100,100")),
                            "roiBack": str(item.get("roiBack", "0,0,100,100")),
                            "mode": str(item.get("mode", "Single")),
                            "method": str(item.get("method", "Default")),
                            "keyword": str(item.get("keyword", "")),
                            "description": str(item.get("description", "")),
                        }
                    )
                elif rule_type == "click":
                    rules.append(
                        {
                            "itemName": str(item.get("itemName", "")),
                            "roiFront": str(item.get("roiFront", "0,0,100,100")),
                            "roiBack": str(item.get("roiBack", "0,0,100,100")),
                            "description": str(item.get("description", "")),
                        }
                    )
                elif rule_type == "swipe":
                    rules.append(
                        {
                            "itemName": str(item.get("itemName", "")),
                            "roiFront": str(item.get("roiFront", "0,0,100,100")),
                            "roiBack": str(item.get("roiBack", "0,0,100,100")),
                            "mode": str(item.get("mode", "default")),
                            "description": str(item.get("description", "")),
                        }
                    )
                elif rule_type == "long_click":
                    rules.append(
                        {
                            "itemName": str(item.get("itemName", "")),
                            "roiFront": str(item.get("roiFront", "0,0,100,100")),
                            "roiBack": str(item.get("roiBack", "0,0,100,100")),
                            "duration": int(item.get("duration", 1000)),
                            "description": str(item.get("description", "")),
                        }
                    )

        if rule_type == "list":
            list_meta = merge_list_meta_with_defaults(list_meta)
        rules = [merge_rule_with_defaults(rule_type, item) for item in rules]

        rule_type_locked = rule_type in ALLOWED_RULE_TYPE and len(rules) > 0

        return {
            "task_name": task_name,
            "json_relpath": str(target_json.relative_to(task_root).as_posix()),
            "rule_type": rule_type,
            "rule_type_locked": rule_type_locked,
            "rules": rules,
            "list_meta": list_meta,
        }

    @staticmethod
    def _resolve_rule_image_path(task_root: Path, target_json: Path, image_name: str) -> tuple[Path, str]:
        image_rel = str(image_name or "").strip().replace("\\", "/")
        if not image_rel:
            raise AnnotatorError("invalid_path", "image_name 不能为空", 400)
        rel = Path(image_rel)
        if rel.is_absolute():
            raise AnnotatorError("invalid_path", "image_name 必须是相对路径", 400)
        target = (target_json.parent / rel).resolve()
        AnnotatorManager._ensure_within_root(target, task_root)
        if target.suffix.lower() not in ALLOWED_IMAGE_EXT:
            raise AnnotatorError("invalid_image_ext", "目标图片后缀不受支持", 400)
        return target, image_rel

    @staticmethod
    def get_rule_image_file(task_name: str, json_relpath: str, image_name: str) -> Path:
        task_root, target_json = AnnotatorManager._resolve_json_path(task_name, json_relpath)
        target, image_rel = AnnotatorManager._resolve_rule_image_path(task_root, target_json, image_name)
        if not target.exists() or not target.is_file():
            raise AnnotatorError("image_not_found", f"图片不存在: {image_rel}", 404)
        return target

    def delete_rule_image(self, task_name: str, json_relpath: str, image_name: str) -> dict[str, Any]:
        task_root, target_json = self._resolve_json_path(task_name, json_relpath)
        target, image_rel = self._resolve_rule_image_path(task_root, target_json, image_name)

        if target.exists() and not target.is_file():
            raise AnnotatorError("invalid_path", f"目标图片不是文件: {image_rel}", 400)

        removed = False
        if target.exists():
            try:
                target.unlink()
            except OSError as e:
                raise AnnotatorError("delete_image_failed", f"删除图片失败: {image_rel}", 500) from e
            removed = True

        logger.info(
            f"[annotator] delete rule image, task={task_name}, target={target}, removed={removed}"
        )

        return {
            "removed": removed,
            "image_name": image_rel,
            "target_image": str(target.relative_to(PROJECT_ROOT).as_posix()),
            "target_json": str(target_json.relative_to(task_root).as_posix()),
        }

    @staticmethod
    def _list_item_image_name(item_name: str) -> str:
        name = str(item_name or "").strip()
        if not name:
            raise AnnotatorError("invalid_rule", "list 项缺少 itemName", 400)
        return f"{name}.png"

    @classmethod
    def get_list_item_image_file(cls, task_name: str, json_relpath: str, item_name: str) -> Path:
        return cls.get_rule_image_file(task_name, json_relpath, cls._list_item_image_name(item_name))

    @staticmethod
    def _parse_roi_tuple(value: str) -> tuple[int, int, int, int]:
        roi = AnnotatorManager._parse_roi(value)
        x, y, w, h = [float(v) for v in roi.split(",")]
        return int(round(x)), int(round(y)), int(round(w)), int(round(h))

    @staticmethod
    def _load_session_bgr_image(session: AnnotatorSession, image_id: str) -> tuple[np.ndarray, Path]:
        image = session.get_image(image_id)
        if image is None:
            raise AnnotatorError("image_not_found", f"图片不存在: {image_id}", 404)
        image_path = image.path
        if not image_path.exists():
            raise AnnotatorError("image_not_found", "源图片文件不存在", 404)
        raw = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if raw is None:
            raise AnnotatorError("invalid_image_data", "源图片读取失败", 400)
        return raw, image_path

    def test_rule(
        self,
        session_id: str,
        image_id: str,
        task_name: str,
        json_relpath: str,
        rule_type: str,
        rule: dict[str, Any],
        list_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(rule, dict):
            raise AnnotatorError("invalid_rule", "rule 必须是对象", 400)
        if list_meta is not None and not isinstance(list_meta, dict):
            raise AnnotatorError("invalid_rule", "list_meta 必须是对象", 400)
        session = self._get_session(session_id)
        _, source_path = self._load_session_bgr_image(session, image_id)

        if rule_type == "image":
            item_name = str(rule.get("itemName", "")).strip() or "unnamed"
            image_name = str(rule.get("imageName", "")).strip()
            if not image_name:
                raise AnnotatorError("invalid_rule", "image 规则缺少 imageName", 400)
            method = str(rule.get("method", field_default("image", "method", "Template matching"))).strip() or field_default("image", "method", "Template matching")
            threshold = self._parse_threshold(rule.get("threshold", 0.8))
            roi_back = self._parse_roi_tuple(str(rule.get("roiBack", "")))
            task_root, target_json = self._resolve_json_path(task_name, json_relpath)
            template, _ = self._resolve_rule_image_path(task_root, target_json, image_name)
            if not template.exists() or not template.is_file():
                raise AnnotatorError("image_not_found", f"图片不存在: {image_name}", 404)
            from module.atom.image import RuleImage

            target = RuleImage(
                roi_front=self._parse_roi_tuple(str(rule.get("roiFront", "0,0,100,100"))),
                roi_back=roi_back,
                method=method,
                threshold=threshold,
                file=str(template),
            )
            detail = detect_image_detail(str(source_path), target)
            return {
                "rule_type": "image",
                "item_name": item_name,
                "image_name": image_name,
                "matched": bool(detail.get("matched", False)),
                "similarity": float(detail.get("similarity", 0.0)),
                "roiFront": self._parse_roi(str(detail.get("roiFront", rule.get("roiFront", "0,0,100,100")))),
                "roiBack": self._parse_roi(str(detail.get("roiBack", rule.get("roiBack", "0,0,100,100")))),
                "threshold": threshold,
                "message": str(detail.get("message", "not_match")),
                "target_json": str(target_json.relative_to(task_root).as_posix()),
            }

        if rule_type == "ocr":
            item_name = str(rule.get("itemName", "")).strip() or "unnamed"
            # 复用保存入口的校验（含 mode 枚举）；测试仍允许省略 itemName
            self._normalize_ocr_rules([{**rule, "itemName": item_name}])
            mode = str(rule.get("mode", field_default("ocr", "mode", "Single"))).strip() or field_default("ocr", "mode", "Single")
            method = str(rule.get("method", "Default")).strip() or "Default"
            keyword = str(rule.get("keyword", "")).strip()
            roi_front = self._parse_roi_tuple(str(rule.get("roiFront", "")))
            roi_back = self._parse_roi_tuple(str(rule.get("roiBack", "")))
            from module.atom.ocr import RuleOcr

            target = RuleOcr(
                name=item_name,
                mode=mode,
                method=method,
                roi=roi_front,
                area=roi_back,
                keyword=keyword,
            )
            detail = detect_ocr_detail(str(source_path), target)
            return {
                "rule_type": "ocr",
                "item_name": item_name,
                "matched": bool(detail.get("matched", False)),
                "similarity": float(detail.get("similarity", 0.0)),
                "text": str(detail.get("text", "")),
                "keyword": keyword,
                "roiFront": self._parse_roi(str(detail.get("roiFront", rule.get("roiFront", "0,0,100,100")))),
                "roiBack": self._parse_roi(str(detail.get("roiBack", rule.get("roiBack", "0,0,100,100")))),
                "message": str(detail.get("message", "not_match")),
            }

        if rule_type == "list":
            if not list_meta:
                raise AnnotatorError("invalid_rule", "list 测试缺少 list_meta", 400)

            item_name = str(rule.get("itemName", "")).strip()
            if not item_name:
                raise AnnotatorError("invalid_rule", "list 项缺少 itemName", 400)

            list_type = str(list_meta.get("type", field_default("list", "type", "image"))).strip() or field_default("list", "type", "image")
            if list_type not in ALLOWED_LIST_MODE:
                raise AnnotatorError("invalid_rule", f"list_meta.type 不支持: {list_type}", 400)
            list_roi_back = self._parse_roi_tuple(str(list_meta.get("roiBack", "")))
            # 每项使用自身的 roiFront，缺失时回退到列表 roiBack
            list_roi_front = self._parse_roi_tuple(
                str(rule.get("roiFront", list_meta.get("roiBack", "")))
            )

            if list_type == "image":
                template = self.get_list_item_image_file(task_name, json_relpath, item_name)
                from module.atom.image import RuleImage

                target = RuleImage(
                    roi_front=list_roi_front,
                    roi_back=list_roi_back,
                    method="Template matching",
                    threshold=0.8,
                    file=str(template),
                )
                detail = detect_image_detail(str(source_path), target)
                return {
                    "rule_type": "list",
                    "list_type": "image",
                    "item_name": item_name,
                    "image_name": self._list_item_image_name(item_name),
                    "matched": bool(detail.get("matched", False)),
                    "similarity": float(detail.get("similarity", 0.0)),
                    "roiFront": self._parse_roi(str(detail.get("roiFront", rule.get("roiFront", list_meta.get("roiBack", "0,0,100,100"))))),
                    "roiBack": self._parse_roi(str(detail.get("roiBack", self._parse_roi(str(list_meta.get("roiBack", "0,0,100,100")))))),
                    "threshold": 0.8,
                    "message": str(detail.get("message", "not_match")),
                }

            from module.atom.ocr import RuleOcr

            target = RuleOcr(
                name=item_name,
                mode="Full",
                method="Default",
                roi=list_roi_front,
                area=list_roi_back,
                keyword=item_name,
            )
            detail = detect_ocr_detail(str(source_path), target)
            return {
                "rule_type": "list",
                "list_type": "ocr",
                "item_name": item_name,
                "matched": bool(detail.get("matched", False)),
                "similarity": float(detail.get("similarity", 0.0)),
                "text": str(detail.get("text", "")),
                "keyword": item_name,
                "roiFront": self._parse_roi(str(detail.get("roiFront", rule.get("roiFront", list_meta.get("roiBack", "0,0,100,100"))))),
                "roiBack": self._parse_roi(str(detail.get("roiBack", self._parse_roi(str(list_meta.get("roiBack", "0,0,100,100")))))),
                "message": str(detail.get("message", "not_match")),
            }

        raise AnnotatorError("invalid_rule_type", f"不支持测试的 rule_type: {rule_type}", 400)

    def save_rules_and_generate(
        self,
        session_id: str,
        task_name: str,
        json_relpath: str,
        rule_type: str,
        rules: list[dict[str, Any]],
        list_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = self._get_session(session_id)
        if not isinstance(rules, list):
            raise AnnotatorError("invalid_rule", "rules 必须是数组", 400)
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                raise AnnotatorError("invalid_rule", f"第 {index + 1} 条规则必须是对象", 400)
        if list_meta is not None and not isinstance(list_meta, dict):
            raise AnnotatorError("invalid_rule", "list_meta 必须是对象", 400)

        task_root, target_json = self._resolve_json_path(task_name, json_relpath)

        if rule_type == "image":
            payload = self._normalize_image_rules(rules) if rules else []
        elif rule_type == "ocr":
            payload = self._normalize_ocr_rules(rules) if rules else []
        elif rule_type == "click":
            payload = self._normalize_click_rules(rules) if rules else []
        elif rule_type == "swipe":
            payload = self._normalize_swipe_rules(rules) if rules else []
        elif rule_type == "long_click":
            payload = self._normalize_long_click_rules(rules) if rules else []
        elif rule_type == "list":
            payload = self._normalize_list_rules(rules, list_meta)
        else:
            raise AnnotatorError("invalid_rule_type", f"不支持的 rule_type: {rule_type}", 400)

        target_json.parent.mkdir(parents=True, exist_ok=True)

        from filelock import Timeout as FileLockTimeout

        lock = FileLock(f"{target_json}.lock", timeout=10)
        try:
            with lock:
                with atomic_write(target_json, overwrite=True, encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
        except FileLockTimeout as e:
            raise AnnotatorError("rule_save_timeout", "规则文件正在使用中，请稍后重试", 409) from e

        save_status = "success"
        generate_status = "success"
        generate_error = ""
        assets_file = ""
        extract_root = None
        try:
            extract_root, assets_path = self._resolve_assets_extract_target(task_root, target_json)
            assets_file = str(assets_path.relative_to(PROJECT_ROOT).as_posix())
            AssetsExtractor(str(extract_root)).extract()
        except Exception as e:
            generate_status = "failed"
            generate_error = str(e)
            logger.exception(
                f"[annotator] assets generate failed, session={session_id}, task={task_name}, "
                f"target={target_json}, extract_root={extract_root}"
            )

        logger.info(
            f"[annotator] save rules, session={session_id}, task={task_name}, target={target_json}, "
            f"rule_type={rule_type}, save_status={save_status}, generate_status={generate_status}, "
            f"assets_file={assets_file or 'n/a'}"
        )

        rule_count = len(payload.get("list", [])) if isinstance(payload, dict) and "list" in payload else len(payload)

        return {
            "save_status": save_status,
            "generate_status": generate_status,
            "error": generate_error,
            "target_json": str(target_json.relative_to(PROJECT_ROOT).as_posix()),
            "assets_file": assets_file,
            "rule_count": rule_count,
        }

    def save_cropped_image(
        self,
        session_id: str,
        image_id: str,
        task_name: str,
        json_relpath: str,
        image_name: str,
        roi: str,
    ) -> dict[str, Any]:
        session = self._get_session(session_id)
        image = session.get_image(image_id)
        if image is None:
            raise AnnotatorError("image_not_found", f"图片不存在: {image_id}", 404)
        image_path = image.path

        if not image_path.exists():
            raise AnnotatorError("image_not_found", "源图片文件不存在", 404)

        task_root, target_json = self._resolve_json_path(task_name, json_relpath)
        image_rel = Path(str(image_name).replace("\\", "/"))
        if image_rel.is_absolute():
            raise AnnotatorError("invalid_path", "image_name 必须是相对路径", 400)

        target_image = (target_json.parent / image_rel).resolve()
        self._ensure_within_root(target_image, task_root)
        if target_image.suffix.lower() not in ALLOWED_IMAGE_EXT:
            raise AnnotatorError("invalid_image_ext", "目标图片后缀不受支持", 400)

        raw = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if raw is None:
            raise AnnotatorError("invalid_image_data", "源图片读取失败", 400)

        roi_text = self._parse_roi(roi)
        x_f, y_f, w_f, h_f = [float(v) for v in roi_text.split(",")]
        x = int(round(x_f))
        y = int(round(y_f))
        w = int(round(w_f))
        h = int(round(h_f))

        ih, iw = raw.shape[:2]
        x = max(0, min(x, iw - 1))
        y = max(0, min(y, ih - 1))
        w = max(1, min(w, iw - x))
        h = max(1, min(h, ih - y))
        crop = raw[y:y + h, x:x + w]

        target_image.parent.mkdir(parents=True, exist_ok=True)
        ok = cv2.imwrite(str(target_image), crop)
        if not ok:
            raise AnnotatorError("save_image_failed", "保存裁剪图片失败", 500)

        logger.info(
            f"[annotator] save crop image, session={session_id}, image={image_id}, target={target_image}, roi={roi_text}"
        )

        return {
            "save_status": "success",
            "target_image": str(target_image.relative_to(PROJECT_ROOT).as_posix()),
            "roi": roi_text,
        }


annotator_manager = AnnotatorManager()








