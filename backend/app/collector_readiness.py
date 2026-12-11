"""収集を開始しない用途別HMACのreadiness照会。台帳・保存内容には触れない。"""
import hashlib
from app.submission_rpc import unpack,pack,canonical,uuid_text,target_from,MAX_REQUEST,MAX_RESPONSE,reject
from app.submission_provider import ProviderUnavailable

REQUEST_DOMAIN=b'COLLECTOR_READINESS_REQUEST\0'
RESPONSE_DOMAIN=b'COLLECTOR_READINESS_RESPONSE\0'


def response(frame,keys,workspace,target,generation,now):
    try:request=unpack(frame,keys.request_key,REQUEST_DOMAIN,MAX_REQUEST)
    except ProviderUnavailable:return None
    if (not isinstance(request,dict) or set(request)!={'version','operation','workspace_id','target','generation','nonce','issued_at','expires_at'}
            or type(request['version']) is not int or request['version']!=1
            or request['operation']!='READINESS' or workspace is None):reject()
    uuid_text(request['workspace_id']);uuid_text(request['nonce'])
    if (request['workspace_id']!=workspace or target_from(request['target'])!=target
            or type(request['generation']) is not int or request['generation']!=generation
            or any(type(request[k]) is not int for k in ('issued_at','expires_at'))
            or not request['issued_at']<=now<request['expires_at']<=request['issued_at']+5):reject()
    result={'binding':hashlib.sha256(canonical(request)).hexdigest(),'ready':True}
    return pack(result,keys.response_key,RESPONSE_DOMAIN,MAX_RESPONSE)
