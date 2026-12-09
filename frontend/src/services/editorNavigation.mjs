const positiveInt = (value) => {
  const num = Number(value);
  return Number.isInteger(num) && num > 0 ? num : null;
};

/**
 * ホーム画面のエディター導線から優先的に開く担当タスクを選ぶ。
 * 期限が近い未完了タスクを優先し、なければプロジェクト設定済みの担当タスクを選ぶ。
 */
export function pickEditorTargetTask(tasks, preferredTask = null) {
  const list = Array.isArray(tasks) ? tasks : [];
  const hasFullContext = (task) => (
    task != null
    && positiveInt(task.teamId ?? task.team_id) !== null
    && positiveInt(task.project_id) !== null
    && positiveInt(task.id) !== null
  );
  if (hasFullContext(preferredTask)) return preferredTask;
  return list.find((t) => hasFullContext(t) && t.status !== 'DONE')
    || list.find(hasFullContext)
    || null;
}

/**
 * ホーム画面からコード共有画面（code-server 導線）へ渡す遷移先を生成する。
 * code-server の URL へは直接遷移せず、必ず CodeSharing 経由で認証・環境準備を行う。
 */
export function buildCodeSharingEditorRoute(tasks, preferredTask = null) {
  const target = pickEditorTargetTask(tasks, preferredTask);
  if (target) {
    return {
      name: 'CodeSharing',
      query: {
        team: String(positiveInt(target.teamId ?? target.team_id)),
        project: String(positiveInt(target.project_id)),
        task: String(positiveInt(target.id)),
        intent: 'editor',
      },
    };
  }
  const list = Array.isArray(tasks) ? tasks : [];
  const teamOnly = list.find((t) => positiveInt(t?.teamId ?? t?.team_id) !== null);
  if (teamOnly) {
    return {
      name: 'CodeSharing',
      query: {
        team: String(positiveInt(teamOnly.teamId ?? teamOnly.team_id)),
        intent: 'editor',
      },
    };
  }
  return {
    name: 'CodeSharing',
    query: { intent: 'editor' },
  };
}
