# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import inspect
import re
from datetime import timedelta, time, datetime
from typing import Any, get_args

from pydantic import BaseModel, ValidationError, model_validator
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


class FormatValueError(ValueError):
    """格式错误（时长/日期/时间解析失败），仅此类 value_error 允许回退默认值。"""


def datadelta_validator(v: Any) -> timedelta:
    if isinstance(v, str):
        match = _TIMEDELTA_PATTERN.fullmatch(v.strip())
        if not match:
            raise FormatValueError(
                f'Invalid interval value: {v!r}. Expected format: "DD HH:MM:SS"')
        days = int(match.group(1))
        hours = int(match.group(2))
        minutes = int(match.group(3))
        seconds = int(match.group(4))
        if hours >= 24 or minutes >= 60 or seconds >= 60:
            raise FormatValueError(
                f'Invalid interval value: {v!r}. Hours must be < 24, minutes and seconds < 60')
        return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
    return v


def datetime_validator(v: Any) -> datetime:
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v)
        except ValueError as exc:
            raise FormatValueError(str(exc)) from exc
    return v


def time_validator(v: Any) -> time:
    if isinstance(v, str):
        try:
            return time.fromisoformat(v)
        except ValueError as exc:
            raise FormatValueError(str(exc)) from exc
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
    @model_validator(mode='before')
    @classmethod
    def _clamp_numeric_bounds(cls, data: Any) -> Any:
        # 越界数字按约束边界夹取，而不是回退默认值：
        # 旧配置里 ap_limit=-1 表示禁用，回退 300 会把功能悄悄打开。
        # mode='before' 在嵌套模型校验时同样执行，覆盖 ConfigModel 顶层加载路径
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for name, field in cls.model_fields.items():
            if name not in data:
                continue
            raw = data[name]
            if isinstance(raw, bool):
                continue
            if isinstance(raw, (int, float)):
                value = raw
                integral = isinstance(raw, int) or float(raw).is_integer()
            elif isinstance(raw, str):
                try:
                    value = float(raw)
                except ValueError:
                    continue
                integral = value.is_integer()
            else:
                continue
            if value != value:  # NaN 不参与比较
                continue
            new_value = value
            # gt/lt 的 ±1 夹取只对整数字段成立；浮点严格界（如 gt=0 的截图间隔）
            # 夹到 bound+1 会把 0.0 变成 1.0，改用满足约束的字段默认值
            is_int_field = getattr(field, 'annotation', None) is int
            default_value = field.default
            for constraint in field.metadata:
                ge = getattr(constraint, 'ge', None)
                if ge is not None and new_value < ge:
                    new_value = ge
                gt = getattr(constraint, 'gt', None)
                if gt is not None and new_value <= gt:
                    if integral and is_int_field:
                        new_value = gt + 1
                    elif isinstance(default_value, (int, float)) and default_value > gt:
                        new_value = default_value
                le = getattr(constraint, 'le', None)
                if le is not None and new_value > le:
                    new_value = le
                lt = getattr(constraint, 'lt', None)
                if lt is not None and new_value >= lt:
                    if integral and is_int_field:
                        new_value = lt - 1
                    elif isinstance(default_value, (int, float)) and default_value < lt:
                        new_value = default_value
            if new_value == value:
                continue
            # 保持整数性：原来是整数且夹取结果仍是整数时存 int，否则存 float
            if integral and float(new_value).is_integer():
                new_value = int(new_value)
            else:
                new_value = float(new_value)
            from module.logger import logger
            logger.warning(
                f'Field {name} value {raw!r} out of range, clamped to {new_value!r}')
            data[name] = new_value
        return data

    def __init__(self, *args, **kwargs):
        def _is_integral(value: Any) -> bool:
            if isinstance(value, bool):
                return False
            if isinstance(value, int):
                return True
            if isinstance(value, float):
                return value.is_integer()
            if isinstance(value, str):
                try:
                    return float(value).is_integer()
                except ValueError:
                    return False
            return False

        try:
            super().__init__(*args, **kwargs)
        except ValidationError as exc:
            """
            During the initialization of the ConfigBase class,
            if a ValidationError occurs, out-of-range numeric fields are
            clamped to the violated bound and format errors
            (FormatValueError) fall back to the field default; business-rule
            rejections and all other errors are re-raised. Nested fields
            (loc length >= 2) are fixed at the leaf the same way, as long
            as the kwargs path to the leaf is made of dicts.
            """
            from pydantic_core import PydanticUndefined
            range_error_types = ('greater_than_equal', 'greater_than',
                                 'less_than', 'less_than_equal')

            def _default_value(field):
                # default_factory 字段的 default 是 PydanticUndefined，
                # get_default 统一取默认/工厂默认。validated_data 参数需
                # pydantic>=2.10（仓库钉 2.10.0），低版本回退旧签名；
                # 回退仅为低版本环境兜底：只吞签名不匹配的 TypeError，
                # default_factory 自身抛的 TypeError 必须上抛。
                def _is_signature_mismatch(error):
                    message = str(error)
                    return (
                        'validated_data' in message
                        or 'unexpected keyword' in message
                        or 'got an unexpected' in message
                    )

                try:
                    signature = inspect.signature(field.get_default)
                except (TypeError, ValueError):
                    # 个别可调用对象不提供签名，沿用兼容旧签名的回退路径。
                    try:
                        default = field.get_default(
                            call_default_factory=True, validated_data={})
                    except TypeError as type_error:
                        if not _is_signature_mismatch(type_error):
                            raise
                        try:
                            default = field.get_default(call_default_factory=True)
                        except TypeError as fallback_error:
                            if not _is_signature_mismatch(fallback_error):
                                raise
                            default = field.default
                else:
                    parameters = signature.parameters.values()
                    supports_validated_data = any(
                        parameter.name == 'validated_data'
                        or parameter.kind is inspect.Parameter.VAR_KEYWORD
                        for parameter in parameters
                    )
                    if supports_validated_data:
                        default = field.get_default(
                            call_default_factory=True, validated_data={})
                    else:
                        default = field.get_default(call_default_factory=True)
                if default is PydanticUndefined:
                    raise exc
                return default

            def _fix_field_value(field, original_value, error_type, ctx):
                new_value = None
                clamped = False
                if error_type in range_error_types:
                    if error_type == 'greater_than_equal':
                        bound = ctx.get('ge')
                        if bound is not None:
                            new_value, clamped = bound, True
                    elif error_type == 'less_than_equal':
                        bound = ctx.get('le')
                        if bound is not None:
                            new_value, clamped = bound, True
                    elif error_type == 'greater_than':
                        bound = ctx.get('gt')
                        if (bound is not None and _is_integral(original_value)
                                and getattr(field, 'annotation', None) is int):
                            new_value, clamped = bound + 1, True
                    elif error_type == 'less_than':
                        bound = ctx.get('lt')
                        if (bound is not None and _is_integral(original_value)
                                and getattr(field, 'annotation', None) is int):
                            new_value, clamped = bound - 1, True
                    if not clamped:
                        # 无法夹取（非整数或缺少边界）时退回默认值
                        new_value = _default_value(field)
                elif error_type == 'value_error':
                    # 只有格式解析失败允许回退默认值，业务规则拒绝必须上抛
                    if not isinstance(ctx.get('error'), FormatValueError):
                        raise exc
                    new_value = _default_value(field)
                else:
                    raise exc
                return new_value, clamped

            def _nested_model_class(annotation):
                # Optional/Annotated/Union 包装里取第一个 BaseModel 子类
                if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                    return annotation
                for argument in get_args(annotation):
                    nested = _nested_model_class(argument)
                    if nested is not None:
                        return nested
                return None

            # Fix *every* fixable field, not just the first error, otherwise
            # fixing one field still leaves the rest to fail the retry.
            fixed = []
            for exc_info in exc.errors():
                error_type = exc_info.get('type')
                loc = exc_info.get('loc') or ()
                # 值可能来自 positional 参数或 default_factory，kwargs 里没有就无从修补
                if len(loc) < 1 or loc[0] not in kwargs:
                    raise exc

                node = kwargs
                for part in loc[:-1]:
                    if not isinstance(node, dict) or part not in node:
                        raise exc
                    node = node[part]
                if not isinstance(node, dict) or loc[-1] not in node:
                    raise exc
                original_value = node[loc[-1]]

                model_cls = type(self)
                for part in loc[:-1]:
                    if not isinstance(part, str):
                        raise exc
                    parent_field = model_cls.model_fields.get(part)
                    if parent_field is None:
                        raise exc
                    model_cls = _nested_model_class(
                        getattr(parent_field, 'annotation', None))
                    if model_cls is None:
                        raise exc
                if not isinstance(loc[-1], str):
                    raise exc
                field = model_cls.model_fields.get(loc[-1])
                if field is None:
                    raise exc

                ctx = exc_info.get('ctx') or {}
                new_value, clamped = _fix_field_value(
                    field, original_value, error_type, ctx)
                fixed.append((loc, new_value, clamped, original_value))

            from module.logger import logger
            patched_kwargs = dict(kwargs)
            for loc, new_value, clamped, original_value in fixed:
                # 沿路径逐层拷贝 dict，避免改动调用方传入的嵌套 dict
                node = patched_kwargs
                for part in loc[:-1]:
                    child = dict(node[part])
                    node[part] = child
                    node = child
                node[loc[-1]] = new_value
                path = '.'.join(str(part) for part in loc)
                if clamped:
                    logger.warning(
                        f'Field {path} value {original_value!r} out of range, '
                        f'clamped to {new_value!r}')
                else:
                    logger.warning(
                        f'Field {path} has invalid value {original_value!r}, '
                        f'using default value {new_value!r}')
            kwargs = patched_kwargs
            logger.warning(repr(exc))
            logger.warning(str(kwargs))
            super().__init__(*args, **kwargs)
