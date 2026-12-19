from tasks.base_task import BaseTask


class DaemonBase(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        device = getattr(self, 'device', None)
        disable_stuck_detection = getattr(device, 'disable_stuck_detection', None)
        if callable(disable_stuck_detection):
            disable_stuck_detection()

    def restore_stuck_detection(self):
        # disable_stuck_detection 以实例属性覆盖了类方法，删除实例属性即可恢复
        device = getattr(self, 'device', None)
        if device is None:
            return
        for name in ('click_record_check', 'stuck_record_check'):
            if name in device.__dict__:
                del device.__dict__[name]
