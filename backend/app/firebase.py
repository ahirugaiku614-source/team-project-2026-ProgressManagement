import os
import firebase_admin
from firebase_admin import credentials, auth
from fastapi import HTTPException, Security, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

# 秘密鍵ファイルのパス（backend/ フォルダ直下の firebase-credentials.json）
CREDENTIAL_PATH = os.path.join(os.path.dirname(__file__), "..", "firebase-credentials.json")

# Firebase Admin SDK の初期化
if not firebase_admin._apps:
    if os.path.exists(CREDENTIAL_PATH):
        cred = credentials.Certificate(CREDENTIAL_PATH)
        firebase_admin.initialize_app(cred)
    else:
        raise RuntimeError(f"Firebase credentials file not found at: {CREDENTIAL_PATH}")

# Authorization: Bearer <TOKEN> ヘッダーを取得するためのセキュリティ設定
security = HTTPBearer()

def verify_firebase_token(res: HTTPAuthorizationCredentials = Security(security)) -> dict:
    """
    リクエストヘッダーから ID トークンを取得・検証する関数
    """
    token = res.credentials
    try:
        claims = auth.verify_id_token(token, check_revoked=True)
    except (auth.InvalidIdTokenError, auth.UserDisabledError, auth.UserNotFoundError):
        # 期限切れ・失効・署名不一致も InvalidIdTokenError に含まれる。
        claims = None
    except Exception:
        # 公開鍵取得・利用者照会・権限の障害では再検証を省略せず、SDKの詳細を返さない。
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service unavailable",
        ) from None
    if not isinstance(claims, dict) or not isinstance(claims.get("uid"), str) or not claims["uid"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return claims
