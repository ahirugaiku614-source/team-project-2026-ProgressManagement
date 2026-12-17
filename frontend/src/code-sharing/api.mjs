// 認証方法とAPIの起点は既存Editorと同じにする。通信失敗時の代替データや自動再送は持たない。
export class ApiError extends Error {
  constructor(status, code) { super('API操作を完了できませんでした'); this.status = status; this.code = code }
}

export const explanations = {
  LOCAL_FILE_INVALID: '選択したファイル・パス・差分を確認できません。対象とサイズを確認してください。',
  LOCAL_EXPORT_INVALID: '取得時の作業基準を確認できません。担当ファイルを取得し直してください。',
  LOCAL_CONFLICT: '共有版や保存済み変更と競合しています。取り込まず、変更箇所を確認してください。',
  LOCAL_NO_CHANGES: '取り込む変更はありません。',
  HANDOFF_NOT_INTEGRATED: '最後の正式収集に対応する承認と統合完了を確認できません。提出・レビュー履歴を確認してください。',
  HANDOFF_UNAVAILABLE: 'この環境では保存済み変更を引き継げません。',
  HANDOFF_NO_CHANGES: '共有版に追加で引き継ぐ保存済み変更はありません。',
  HANDOFF_CHANGED: '確認後に共有版または保存内容が変わりました。引継ぎ対象を確認し直してください。',
  HANDOFF_CONFLICT: '共有版と保存済み変更が競合しています。元の環境を保持して引継ぎを止めました。',
  PROVISIONING_RETAINED_CAPACITY_EXCEEDED: '休止中を含む作業環境の保持上限に達しました。管理者に確認してください。',
  SYNTHETIC_AUTH_REQUIRED: '合成環境のログイン期限または失効状態を確認してください。ログインし直す必要があります。',
  SYNTHETIC_AUTH_UNAVAILABLE: '合成認証の台帳またはDBを確認できません。変更操作を止め、管理者へ確認してください。',
  ENVIRONMENT_REQUEST_REQUIRED: '「作業環境を準備」から操作してください。準備操作IDを記録してから開始します。',
  ENVIRONMENT_OUTCOME_UNKNOWN: '前の作業環境準備が未確定です。別IDで再実行せず、準備結果を確認してください。',
  EDITOR_GATEWAY_UNAVAILABLE: '安全なcode-server接続経路は未接続です。管理者の配置・実機検証が必要です。',
  EDITOR_CONNECTION_STOPPED: 'このEditorは現在接続できません。休止・再開の状態は「接続条件を確認」で確認してください。',
  CONFIRMATION_NOT_FOUND: 'この変更確認は利用できません。対象を選び直して確認してください。',
  UNSUBMITTED_CHANGES: '保存済みの未提出変更があるため更新しません。先に変更内容を確認してください。',
  ENVIRONMENT_REQUEST_CONFLICT: '同じ準備操作IDが別の操作に使用されています。結果を確認してください。',
  PROVISIONING_CAPACITY_EXCEEDED: '作業環境の同時配備上限に達しています。不要になった環境の整理について管理者に確認してください。',
  EDITOR_PASSWORD_ROUTE_UNVERIFIED: 'Editorの接続元制限を確認できません。専用パスワードの反映は保留されています。',
  EDITOR_PASSWORD_UPDATE_PENDING: '専用パスワードの変更がこのEditorに反映されるまで接続できません。',
  EDITOR_PASSWORD_SETUP_REQUIRED: 'Homeの「Editorパスワード設定」で初期設定を完了してください。',
  EDITOR_PASSWORD_REFILL_REQUIRED: '次のEditor用の設定が必要です。Homeの「エディタへ」から専用パスワードを確認してください。',
  PROVISIONING_RETIRED: 'この作業環境は終了済みです。新しい作業環境を準備してください。',
  PROVISIONING_CONFLICT: '作業環境の配備状態が競合しました。現在の状態を再確認してください。',
  PROVISIONING_UNAVAILABLE: '自動作業環境の配備に失敗しました。既存の作業データ・未提出変更は保持されています。再確認してください。',
  PROVISIONING_RESULT_UNKNOWN: '配備の結果を確認できません。処理済みの可能性があるため再配備せず、状態を確認してください。作業データは保持されています。',
  PROVISIONING_INTERRUPTED: 'サーバー再起動等で作業環境の配備が中断されました。再確認または再配備を実行してください。',
  AUTHENTICATION_REQUIRED: 'ログインし直してください。',
  REVIEW_FORBIDDEN: '担当・チーム所属・操作権限を確認してください。',
  REVIEW_TARGET_NOT_FOUND: '選択したプロジェクトとタスクの対応を確認してください。',
  WORK_BASIS_NOT_FOUND: 'この作業基準は利用できません。',
  WORK_BASIS_INACTIVE: '作業基準が失効または終了しています。新しい作業の準備について管理者に確認してください。',
  WORK_BASIS_REVOKED: '作業環境の世代が変わりました。旧作業基準は利用できません。',
  TASK_FINISHED: '完了したタスクでは新しい変更を提出できません。',
  EDIT_SESSION_UNVERIFIED: '編集セッションの本人・作業環境・期限を確認できません。接続条件を確認してください。',
  CAPTURE_POLICY_MISMATCH: 'このセッションの確認方式が異なります。新しい編集セッションを確認してください。',
  UNSAVED_CHANGES: '未保存の変更があります。作業環境で保存してから確認してください。',
  PREVIEW_EXPIRED: '変更確認の有効期限が切れました。もう一度変更を確認してください。',
  PREVIEW_CHANGED: '確認内容と提出内容が異なります。もう一度変更を確認してください。',
  EMPTY_CAPTURE_UNSUPPORTED: '対象ファイルがありません。初期版では全ファイル削除による変更提出はできません。',
  UNSUPPORTED_EMPTY_TREE: 'この空フォルダー構成は初期版で扱えません。管理者に確認してください。',
  COLLECTION_REVIEW_REQUIRED: '収集の結果を確定できません。再収集せず管理者に確認してください。',
  REVIEW_EVIDENCE_CONFLICT: '保存された証拠が一致しません。別のIDで再提出せず、結果を確認してください。',
  COLLECTION_BASIS_CONFLICT: '収集結果は別の作業基準に結び付いています。転用できません。',
  COLLECTION_NOT_FOUND: 'この収集結果は利用できません。',
  REVIEW_LIMIT_EXCEEDED: 'ファイル数やサイズが上限を超えています。',
  INVALID_REQUEST: '入力内容を確認してください。',
  REVIEW_REQUEST_REJECTED: '操作が拒否されました。対象と現在の状態を確認してください。',
  REVIEW_SERVICE_UNAVAILABLE: '変更管理の検証基盤が未接続、または利用できません。',
  INTEGRATION_CONFLICT: '共有コードの更新、または保存状態との不一致により反映できません。結果を確認してください。自動統合は行いません。',
  NETWORK_UNKNOWN: '通信結果が不明です。自動で再提出せず、結果を確認してください。',
  RESPONSE_INVALID: '応答を確認できません。結果を確認してください。',
  OPERATION_RECORD_UNAVAILABLE: '操作IDを安全に保持できません。操作は開始せず、端末の設定を確認してください。',
}

export function explain(error) {
  // サーバーの未知の文言・内部例外・絶対パスをそのまま画面やログへ出さない。
  return explanations[error?.code] || '情報を取得できません。対象と接続状態を確認してください。'
}

export function createApi({ base = '', getToken, fetchImpl = globalThis.fetch, timeout = 15000 }) {
  return async (path, { method = 'GET', body, signal } = {}) => {
    const responseLimit = (path.endsWith('/environment/local-export') ? 24
      : path.endsWith('/environment/local-preview') ? 8 : 2) * 1024 * 1024
    if (!path.startsWith('/api/') || path.includes('..')) throw new ApiError(422, 'INVALID_REQUEST')
    const timer = AbortSignal.timeout(timeout)
    const deadline = signal ? AbortSignal.any([signal, timer]) : timer
    try {
      // SDKからのトークン取得も待ち続けない。SDK内部処理は取消せないが、期限後にAPI送信しない。
      const token = await new Promise((resolve, reject) => {
        const abort = () => reject(new ApiError(0, 'NETWORK_UNKNOWN'))
        if (deadline.aborted) { abort(); return }
        deadline.addEventListener('abort', abort, { once: true })
        Promise.resolve().then(getToken).then(value => {
          deadline.removeEventListener('abort', abort); resolve(value)
        }, () => { deadline.removeEventListener('abort', abort); reject(new ApiError(0, 'NETWORK_UNKNOWN')) })
      })
      if (!token) throw new ApiError(401, 'AUTHENTICATION_REQUIRED')
      const response = await fetchImpl(base + path, {
        method, signal: deadline, cache: 'no-store',
        ...(path.includes('/environment/local-') ? { mode: 'same-origin', redirect: 'error' } : {}),
        headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      })
      // 既存差分の上限に余裕を持たせつつ、無制限の応答を保持しない。
      let text = ''
      if (response.body?.getReader) {
        const reader = response.body.getReader(); const decoder = new TextDecoder('utf-8', { fatal: true }); let size = 0
        while (true) {
          const { value, done } = await reader.read(); if (done) break
          size += value.byteLength
          if (size > responseLimit) { await reader.cancel(); throw new ApiError(502, 'RESPONSE_INVALID') }
          text += decoder.decode(value, { stream: true })
        }
        text += decoder.decode()
      } else {
        text = await response.text()
        if (new TextEncoder().encode(text).length > responseLimit) throw new ApiError(502, 'RESPONSE_INVALID')
      }
      let data
      try { data = JSON.parse(text) } catch { throw new ApiError(502, 'RESPONSE_INVALID') }
      if (!response.ok) {
        const legacy = response.status === 401 ? 'AUTHENTICATION_REQUIRED' : response.status === 403 ? 'REVIEW_FORBIDDEN'
          : response.status === 404 ? 'REVIEW_TARGET_NOT_FOUND' : response.status === 409 && path.endsWith('/integrate') ? 'INTEGRATION_CONFLICT'
            : response.status === 409 ? 'REVIEW_EVIDENCE_CONFLICT' : 'REVIEW_SERVICE_UNAVAILABLE'
        const code = typeof data?.detail?.code === 'string' && explanations[data.detail.code] ? data.detail.code : legacy
        throw new ApiError(response.status, code)
      }
      return data
    } catch (error) {
      if (error instanceof ApiError) throw error
      throw new ApiError(0, 'NETWORK_UNKNOWN')
    }
  }
}
