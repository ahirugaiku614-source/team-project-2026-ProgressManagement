
from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    field_validator,
    model_validator,
    ConfigDict,
)
from typing import Literal, Optional
from datetime import datetime, date
from uuid import UUID


# ユーザー情報
class UserBase(BaseModel):
    email: EmailStr
    name: Optional[str] = None


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=50, pattern=r"^[^\x00-\x1f\x7f]+$")


class UserCreate(UserBase):
    firebase_uid: str


class UserResponse(UserBase):
    id: int
    firebase_uid: str
    created_at: datetime

    class Config:
        from_attributes = True


# 個人タスク
class TaskBase(BaseModel):
    title: str
    description: Optional[str] = None
    status: str = "todo"


class TaskCreate(TaskBase):
    pass


class TaskResponse(TaskBase):
    id: int
    user_id: int
    created_at: datetime

    class Config:
        from_attributes = True


# チーム作成
class TeamCreate(BaseModel):
    name: str
    description: Optional[str] = None


# プロジェクト作成
class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: Optional[str] = None

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value


# プロジェクト情報
class ProjectResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    team_id: int
    created_by: int
    created_at: datetime

    class Config:
        from_attributes = True


class ProjectRepositoryState(BaseModel):
    project_id: int
    repository_state: Literal["missing", "ready", "incomplete"]
    default_branch: str = "main"


class ProjectWorkspaceState(ProjectRepositoryState):
    user_id: int
    workspace_state: Literal["missing", "ready", "incomplete"]


class ChangeRequestCreate(BaseModel):
    # 他人のユーザーID・パス・Gitコマンドなどの余計な入力も受け付けない。
    model_config = ConfigDict(extra="forbid")

    request_key: UUID
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=10000)

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("title", "description")
    @classmethod
    def validate_utf8(cls, value):
        if value is not None:
            value.encode("utf-8")
            if any(
                ord(c) < 32 and c not in "\n\r\t"
                or ord(c) == 127
                for c in value
            ):
                raise ValueError("Control characters are not allowed.")
        return value


class ChangeRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    submitted_by: int
    submitter_name: Optional[str] = None
    request_key: UUID
    title: str
    description: Optional[str]
    state: Literal["OPEN", "CLOSED"]
    snapshot_commit: str
    base_commit: str
    git_ref: str
    created_at: datetime
    updated_at: datetime

    review_decision: Literal[
        "PENDING",
        "APPROVED",
        "CHANGES_REQUESTED"
    ] = "PENDING"

    reviewer_id: Optional[int] = None
    reviewer_name: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_reason: Optional[str] = None


class ChangeRequestApprove(BaseModel):
    """承認にユーザーIDやGit情報は不要。指定されても信用せず422で拒否する。"""
    model_config = ConfigDict(extra="forbid")


class ChangeRequestChanges(BaseModel):
    """差し戻しは理由だけを受け付け、判定者・判定日時はサーバーが決める。"""
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason", mode="before")
    @classmethod
    def trim_reason(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("reason")
    @classmethod
    def validate_reason_text(cls, value):
        value.encode("utf-8")

        if any(
            (ord(c) < 32 and c not in "\n\r\t")
            or ord(c) == 127
            for c in value
        ):
            raise ValueError("Control characters are not allowed.")

        return value


class ChangeRequestIntegrate(BaseModel):
    """統合先・ユーザー・操作IDはサーバーで確定する。本文での指定を拒否する。"""
    model_config = ConfigDict(extra="forbid")


class ChangeRequestIntegrationResponse(BaseModel):
    """PREPAREDを未統合と断定しない。再送でGitを照合してから確定する。"""
    model_config = ConfigDict(from_attributes=True)

    change_request_id: int
    project_id: int
    operation_id: UUID
    integrated_by: int
    status: Literal["PREPARED", "COMPLETED"]
    prepared_at: datetime
    integrated_at: Optional[datetime]
    main_before: Optional[str]
    main_after: str


class ChangedFileResponse(BaseModel):
    path: str
    change: Literal["A", "M", "D"]
    binary: bool
    mode_changed: bool
    patch: Optional[str]
    truncated: bool


class ChangeRequestDiffResponse(BaseModel):
    base_commit: str
    snapshot_commit: str
    files: list[ChangedFileResponse]
    truncated: bool


# チーム情報の返却データ
class TeamResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    invite_code: str
    created_at: datetime

    class Config:
        from_attributes = True


# 招待コードによるチーム参加
class TeamJoinRequest(BaseModel):
    invite_code: str


# チームメンバー情報
class TeamMemberResponse(BaseModel):
    user_id: int
    name: Optional[str] = None
    email: EmailStr
    role: str
    joined_at: datetime

    class Config:
        from_attributes = True


# ==========================================
# スケジュール・チームタスク管理
# ==========================================

# チームタスク作成・更新時の入力データ
class TeamTaskCreate(BaseModel):
    title: str
    description: Optional[str] = None

    # TODO / IN_PROGRESS / DONE
    status: str = "TODO"

    # 担当者
    assignee_id: Optional[int] = None

    # 所属プロジェクト
    project_id: Optional[int] = Field(default=None, gt=0)

    # 作業開始日
    start_date: Optional[date] = None

    # 作業終了予定日
    due_date: Optional[date] = None

    # タスク名の入力チェック
    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        value = value.strip()

        if not value:
            raise ValueError("タスク名を入力してください。")

        return value

    # 開始日と終了予定日のチェック
    @model_validator(mode="after")
    def validate_schedule_dates(self):
        if (
            self.start_date is not None
            and self.due_date is not None
            and self.start_date > self.due_date
        ):
            raise ValueError(
                "終了予定日は開始日以降に設定してください。"
            )

        return self


# チームタスクの返却データ
class TeamTaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: Optional[str] = None
    status: str

    # 作成者
    user_id: int

    # 所属チーム
    team_id: int

    # 所属プロジェクト
    project_id: Optional[int] = None

    # 担当者
    assignee_id: Optional[int] = None

    # 作業期間
    start_date: Optional[date] = None
    due_date: Optional[date] = None

    # 作成・更新日時
    created_at: datetime
    updated_at: datetime


# ==========================================
# コードファイル管理
# ==========================================

# コードファイル作成・更新用
class CodeFileCreate(BaseModel):
    name: str
    language: str
    content: str = ""


# コードファイル更新用
class CodeFileUpdate(BaseModel):
    name: str
    language: str
    content: str


# コードファイル取得用
class CodeFileResponse(BaseModel):
    id: int
    user_id: int
    name: str
    language: str
    content: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
