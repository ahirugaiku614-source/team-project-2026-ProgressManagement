const positiveInt = (value) => {
  const num = Number(value);
  return Number.isInteger(num) && num > 0 ? num : null;
};

export async function prepareHomeEditor(model, target, current, beforeProvision) {
  const state = model.state
  const available = () => current() && !state.error
  const team = positiveInt(target.teamId ?? target.team_id)
  const project = positiveInt(target.project_id)
  const task = positiveInt(target.id)
  await model.bootstrap()
  if (!available() || !state.me || !state.teams.some(row => row.id === team)) return
  await model.selectTeam(team)
  if (!available() || !state.membership || !state.tasks.some(row =>
    row.id === task && row.project_id === project && row.status !== 'DONE')) return
  await model.selectProject(project, { includeReviews: false })
  if (!available() || state.projectId !== project) return
  await model.selectTask(task)
  if (!available() || state.taskId !== task) return
  if (beforeProvision && state.environment?.provisioning_enabled &&
      (state.basis?.state !== 'ACTIVE' || state.environment.provisioning_state === 'NOT_PROVISIONED')) {
    if (!await beforeProvision() || !available()) return
  }
  await model.ensureEditorConnection()
  if (available()) return state.editorUrl
}

/**
 * ホーム画面のエディター導線から優先的に開く担当タスクを選ぶ。
 * 期限が近い未完了タスクを優先し、なければプロジェクト設定済みの担当タスクを選ぶ。
 */
export function pickEditorTargetTask(tasks, preferredTask = null) {
  const list = Array.isArray(tasks) ? tasks : [];
  const isEligible = (task) => (
    task != null
    && task.status !== 'DONE'
    && positiveInt(task.teamId ?? task.team_id) !== null
    && positiveInt(task.project_id) !== null
    && positiveInt(task.id) !== null
  );
  if (isEligible(preferredTask)) return preferredTask;
  return list.find(isEligible) || null;
}

// 同順位の担当タスクは一覧の偶然の並びで開かず、Homeで選べるようにする。
export function homeEditorChoices(tasks, preferredTask) {
  const eligible = tasks.filter(task => pickEditorTargetTask([task]) === task)
  const first = pickEditorTargetTask(eligible, preferredTask)
  if (!first) return []
  return eligible.filter(task => (task.due_date || null) === (first.due_date || null))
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
