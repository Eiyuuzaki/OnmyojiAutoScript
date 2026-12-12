from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from module.server.auth import AuthError, get_auth_service, launch_proof


auth_app = APIRouter(prefix='/auth', tags=['auth'])


class PairBody(BaseModel):
    code: str
    client_id: str


def _raise(error: AuthError):
    headers = {'Retry-After': str(error.retry_after)} if error.retry_after else None
    raise HTTPException(error.status_code, error.detail, headers=headers)


@auth_app.get('/status')
def status(request: Request):
    service = get_auth_service()
    try:
        result = service.status(request.scope.get('auth_token_hash'))
    except AuthError as e:
        _raise(e)
    result['auth_required'] = True
    result['loopback'] = bool(request.scope.get('auth_loopback'))
    # 撤销最后一个令牌仍会保留存档，不能把它当作首次联动。
    if (result['loopback'] and request.headers.get('x-oasx-launch-probe') == '1'
            and not result['paired'] and not service.path.exists()):
        proof = launch_proof(request.headers.get('x-oasx-challenge', ''))
        if proof:
            result['launch_proof'] = proof
    return result


@auth_app.post('/pair/start')
def pair_start(request: Request):
    if not request.scope.get('auth_loopback'):
        raise HTTPException(403, '配对仅允许真实回环客户端')
    client_host = request.client.host if request.client else 'unknown'
    try:
        return get_auth_service().start_pair(client_host)
    except AuthError as e:
        _raise(e)


@auth_app.post('/pair')
def pair(body: PairBody, request: Request):
    client_host = request.client.host if request.client else 'unknown'
    try:
        return get_auth_service().pair(body.code, body.client_id, client_host)
    except AuthError as e:
        _raise(e)


def _current_hash(request: Request) -> str:
    token_hash = request.scope.get('auth_token_hash')
    if token_hash is None:
        raise HTTPException(401, '需要当前 Bearer 令牌', headers={'WWW-Authenticate': 'Bearer'})
    if (request.scope.get('auth_record') or {}).get('admin'):
        raise HTTPException(403, '静态管理员令牌不支持轮换或撤销')
    return token_hash


@auth_app.post('/rotate')
def rotate(request: Request):
    token_hash = _current_hash(request)
    try:
        return get_auth_service().rotate(token_hash)
    except AuthError as e:
        _raise(e)


@auth_app.post('/rotate/commit')
async def rotate_commit(request: Request):
    token_hash = _current_hash(request)
    # 手动校验，避免框架在错误响应中回显提交的内容。
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(400, '需要 JSON 请求体')
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, '请求体不是有效 JSON') from None
    if not isinstance(body, dict) or body.keys() != {'next_hash'}:
        raise HTTPException(400, '只允许提交 next_hash')
    try:
        return await run_in_threadpool(get_auth_service().rotate_commit, token_hash, body['next_hash'])
    except AuthError as e:
        _raise(e)


@auth_app.post('/revoke')
def revoke(request: Request):
    token_hash = _current_hash(request)
    try:
        get_auth_service().revoke(token_hash)
    except AuthError as e:
        _raise(e)
    return {'success': True}
