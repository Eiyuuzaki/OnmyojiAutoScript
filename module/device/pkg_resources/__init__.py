import os
import re
import sys

from module.base.decorator import cached_property
from module.logger import logger

"""
Importing pkg_resources is so slow, like 0.4 ~ 1.0s, just google it you will find it indeed really slow.
Since it was some kind of standard library there is no way to modify it or speed it up.
So here's a poor but fast implementation of pkg_resources returning the things in need.

To patch:
```
# Patch pkg_resources before importing adbutils and uiautomator2
from module.device.pkg_resources import get_distribution
# Just avoid being removed by import optimization
_ = get_distribution
```
"""
# Inject sys.modules, pretend we have pkg_resources imported
try:
    sys.modules['pkg_resources'] = sys.modules['module.device.pkg_resources']
except KeyError:
    logger.error('Patch pkg_resources failed, patch module does not exists')


def remove_suffix(s, suffix):
    """
    Remove suffix of a string or bytes like `string.removesuffix(suffix)`, which is on Python3.9+

    Args:
        s (str, bytes):
        suffix (str, bytes):

    Returns:
        str, bytes:
    """
    if not suffix:
        return s
    return s[:-len(suffix)] if s.endswith(suffix) else s


class FakeDistributionObject:
    def __init__(self, dist, version):
        self.dist = dist
        self.version = version

    @property
    def key(self):
        return re.sub(r'[-_.]+', '-', self.dist).lower()

    @property
    def project_name(self):
        return self.dist

    def __str__(self):
        return f'{self.__class__.__name__}({self.dist}={self.version})'

    __repr__ = __str__


class PackageCache:
    @cached_property
    def site_packages(self):
        # Just whatever library to locate the `site-packages` directory
        try:
            import requests
            path = os.path.abspath(os.path.join(requests.__file__, '../../'))
            return path
        except Exception:
            import sysconfig
            return sysconfig.get_paths()['purelib']

    @cached_property
    def dict_installed_packages(self):
        """
        Returns:
            dict: Key: str, normalized package name
                Value: FakeDistributionObject
        """
        dic = {}
        try:
            files = os.listdir(self.site_packages)
        except OSError:
            return dic
        for file in files:
            # mxnet_cu101-1.6.0.dist-info
            # adbutils-0.11.0-py3.7.egg-info
            res = re.match(r'^(.+?)-([0-9][a-zA-Z0-9.!+]*)(?:-py[0-9.]+)?\.(?:dist-info|egg-info|egg)$', file)
            if res:
                obj = FakeDistributionObject(
                    dist=res.group(1),
                    version=res.group(2),
                )
                dic[obj.key] = obj

        return dic


PACKAGE_CACHE = PackageCache()


def resource_filename(*args):
    if len(args) == 2:
        return os.path.abspath(os.path.join(PACKAGE_CACHE.site_packages, *args))
    return None


def get_distribution(dist):
    """
    Return a current distribution object for a Requirement or string.

    Raises:
        DistributionNotFound: If the distribution is not installed,
            matching the pkg_resources contract instead of returning None.
    """
    name = getattr(dist, 'key', None) or getattr(dist, 'project_name', None) or str(dist)
    key = re.sub(r'[-_.]+', '-', name).lower()
    obj = PACKAGE_CACHE.dict_installed_packages.get(key)
    if obj is not None:
        return obj
    if key == 'adbutils':
        return FakeDistributionObject('adbutils', '0.11.0')
    if key == 'uiautomator2':
        return FakeDistributionObject('uiautomator2', '2.16.17')
    raise DistributionNotFound(
        f'The {name!r} distribution was not found and is required by the application'
    )


class DistributionNotFound(ImportError):
    pass
