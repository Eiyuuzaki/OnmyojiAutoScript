# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import re
from datetime import timedelta, time, datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic import (BeforeValidator,
                      PlainSerializer,
                      WithJsonSchema,
                      field_serializer,
                      SerializationInfo)
from typing_extensions import Annotated


def format_timedelta(tdelta: timedelta):
    days = tdelta.days
    hours, rem = divmod(tdelta.seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{days:02d} {hours:02d}:{minutes:02d}:{seconds:02d}"

_TIMEDELTA_PATTERN = re.compile(r'(\d{1,2})\s+(\d{1,2}):(\d{1,2}):(\d{1,2})')


def datadelta_validator(v: Any) -> timedelta:
    if isinstance(v, str):
        match = _TIMEDELTA_PATTERN.fullmatch(v.strip())
        if not match:
            raise ValueError(
                f'Invalid interval value: {v!r}. Expected format: "DD HH:MM:SS"')
        days = int(match.group(1))
        hours = int(match.group(2))
        minutes = int(match.group(3))
        seconds = int(match.group(4))
        if hours >= 24 or minutes >= 60 or seconds >= 60:
            raise ValueError(
                f'Invalid interval value: {v!r}. Hours must be < 24, minutes and seconds < 60')
        return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
    return v


def datetime_validator(v: Any) -> datetime:
    if isinstance(v, str):
        return datetime.fromisoformat(v)
    return v


def time_validator(v: Any) -> time:
    if isinstance(v, str):
        return time.fromisoformat(v)
    return v


MultiLine = Annotated[str,
                      WithJsonSchema({'type': 'multi_line'}),]


TimeDelta = Annotated[timedelta,
                      BeforeValidator(datadelta_validator),
                      PlainSerializer(format_timedelta, return_type=str),
                      WithJsonSchema({'type': 'time_delta'}),]

DateTime = Annotated[datetime,
                     BeforeValidator(datetime_validator),
                     PlainSerializer(lambda v: v.strftime('%Y-%m-%d %H:%M:%S') if isinstance(v, datetime) else v, return_type=str),
                     WithJsonSchema({'type': 'date_time'}),]

Time = Annotated[time,
                 BeforeValidator(time_validator),
                 PlainSerializer(lambda v: v.strftime('%H:%M:%S'), return_type=str),
                 WithJsonSchema({'type': 'time'}),]

# ---------------------------------------------------------------------------------------------------------------------

@classmethod
def serializer_exclude(cls, value: any, info: SerializationInfo):
    if info.context and info.context.get('hide', False):
        return 0xABCDEF
    return value


def dynamic_hide(*fields: str,):
    return field_serializer(*fields)(serializer_exclude)


class ConfigBase(BaseModel):
    def __init__(self, *args, **kwargs):
        try:
            super().__init__(*args, **kwargs)
        except ValidationError as exc:
            """
            During the initialization of the ConfigBase class, 
            if a ValidationError occurs, the default value of the field is used to initialize the field, 
            and the exception is re-raised after the initialization is complete.
            """
            range_error_types = ('greater_than_equal', 'greater_than',
                                 'less_than', 'less_than_equal', 'value_error')
            # Substitute defaults for *every* out-of-range field, not just the
            # first error, otherwise fixing one field still leaves the rest
            # to fail the retry.
            fixed_keys = []
            for exc_info in exc.errors():
                if exc_info.get('type') not in range_error_types:
                    raise exc
                loc = exc_info.get('loc') or ()
                if len(loc) != 1 or loc[0] not in self.model_fields:
                    raise exc
                # 格式类非法值（value_error）同样字段级回退默认，避免单个手改
                # 字段让整个配置加载失败；无默认值的字段无法回退，维持上抛
                from pydantic_core import PydanticUndefined
                if self.model_fields[loc[0]].default is PydanticUndefined:
                    raise exc
                fixed_keys.append(loc[0])
            from module.logger import logger

            for val_error_key in fixed_keys:
                default_value = self.model_fields[val_error_key].default
                original_value = kwargs.get(val_error_key, '<missing>')
                kwargs[val_error_key] = default_value
                logger.warning(
                    f'Field {val_error_key} has invalid value {original_value!r}, '
                    f'using default value {default_value!r}')
            logger.warning(repr(exc))
            logger.warning(str(kwargs))
            super().__init__(*args, **kwargs)


