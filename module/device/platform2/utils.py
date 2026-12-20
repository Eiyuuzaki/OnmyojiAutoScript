import os
import threading
from typing import Callable, Generic, TypeVar, overload

T = TypeVar("T")


class cached_property(Generic[T]):
    """
    cached-property from https://github.com/pydanny/cached-property
    Add typing support

    A property that is only computed once per instance and then replaces itself
    with an ordinary attribute. Deleting the attribute resets the property.
    Source: https://github.com/bottlepy/bottle/commit/fa7733e075da0d790d809aa3d2f53071897e6f76
    """

    def __init__(self, func: Callable[..., T]):
        self.func = func
        self._lock = threading.RLock()

    @overload
    def __get__(self, obj: None, cls) -> 'cached_property[T]': ...

    @overload
    def __get__(self, obj, cls) -> T: ...

    def __get__(self, obj, cls) -> T:
        if obj is None:
            return self

        name = self.func.__name__
        if name in obj.__dict__:
            return obj.__dict__[name]
        with self._lock:
            if name in obj.__dict__:
                return obj.__dict__[name]
            value = obj.__dict__[name] = self.func(obj)
            return value


def iter_folder(folder, is_dir=False, ext=None):
    """
    Args:
        folder (str):
        is_dir (bool): True to iter directories only
        ext (str): File extension, such as `.yaml`

    Yields:
        str: Absolute path of files
    """
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return

    for entry in entries:
        try:
            entry_is_dir = entry.is_dir()
        except OSError:
            continue
        sub = entry.path.replace('\\\\', '/').replace('\\', '/')
        if is_dir:
            if entry_is_dir:
                yield sub
        elif ext is not None:
            if not entry_is_dir:
                _, extension = os.path.splitext(entry.name)
                if extension == ext:
                    yield sub
        else:
            yield sub
