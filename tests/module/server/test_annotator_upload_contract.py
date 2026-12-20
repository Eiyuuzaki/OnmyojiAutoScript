"""Offline contract tests for PR #1 S-21 upload pixel cap and batch rollback."""

import base64
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

import module.server.tool as tool_mod
from module.server.tool import AnnotatorError, AnnotatorManager, AnnotatorSession


def png_payload(name='sample.png'):
    ok, buf = cv2.imencode('.png', np.zeros((2, 2, 3), dtype=np.uint8))
    assert ok
    content = base64.b64encode(buf.tobytes()).decode('ascii')
    return {'name': name, 'content_base64': content}


def make_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(tool_mod, 'ANNOTATOR_ROOT', tmp_path)
    session = AnnotatorSession('contract-session')
    manager = object.__new__(AnnotatorManager)
    manager._get_session = lambda session_id: session
    return manager, session


def test_s21_valid_upload_writes_file_and_registers_session_image(monkeypatch, tmp_path):
    manager, session = make_manager(monkeypatch, tmp_path)

    result = manager.save_uploaded_images_base64('contract-session', [png_payload()])

    assert len(result) == 1
    assert result[0]['name'] == 'sample.png'
    assert len(session.images) == 1
    saved = list(session.upload_dir.iterdir())
    assert len(saved) == 1 and saved[0].is_file()


def test_s21_oversized_pixels_rejected_and_batch_rolled_back(monkeypatch, tmp_path):
    manager, session = make_manager(monkeypatch, tmp_path)
    oversized = np.broadcast_to(
        np.zeros((1, 1, 3), dtype=np.uint8), (7001, 6000, 3))
    decoded = iter([np.zeros((2, 2, 3), dtype=np.uint8), oversized])
    monkeypatch.setattr(tool_mod.cv2, 'imdecode', lambda data, flags: next(decoded))

    with pytest.raises(AnnotatorError) as exc:
        manager.save_uploaded_images_base64(
            'contract-session', [png_payload('ok.png'), png_payload('huge.png')])

    assert exc.value.code == 'image_too_large'
    assert exc.value.status_code == 413
    assert '已回滚会话图片 1 张' in exc.value.message
    # 第一张已入会话的图片连同落盘文件都被回滚
    assert session.images == {}
    assert list(session.upload_dir.iterdir()) == []
