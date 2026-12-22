"""protocol.py — C/S 线协议模型（SP1）

C 与 S 之间所有 HTTP body 的单一事实源。端点：

  POST /api/v1/team/register          RegisterRequest  -> RegisterResponse
  POST /api/v1/team/upload            UploadRequest    -> UploadResponse
  GET  /api/v1/team/sync              (query)          -> SyncResponse
  GET  /api/v1/team/skill/{n}/bundle  (query)          -> application/octet-stream
  POST /api/v1/team/push-edit         (multipart)      -> PushEditResponse
  POST /api/v1/team/generate          GenerateRequest  -> {job_id}
  GET  /api/v1/team/generate/{id}/events  SSE 日志流
  POST /api/v1/team/client-activity   ClientActivityRequest -> {ok}

鉴权（除 register 外所有端点）：HTTP header
  X-Xskill-Token   = server join token
  X-Xskill-Client  = client_id
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Side = Literal["main", "staging"]
Bucket = Literal["pinned", "ranked", "recommended"]  # P2-2.4: pinned = закреплено пользователем/admin-ом
SkillSource = Literal["repo", "skillhub"]


class RegisterRequest(BaseModel):
    token: str
    client_label: str = ""
    hostname: str = ""
    # Клиент сам сообщает client_id, уже имеющийся в локальном state, и хочет, чтобы сервер продолжил его использовать —
    # сервер решает по приоритетам (подробнее в client_registry.register); None = у клиента
    # нет исторической идентификации (первое подключение или state потерян), сервер сам выдаёт новый или ищет по отпечатку.
    claimed_client_id: str | None = None
    # Явный ключ идентификации ``--name <userid>``. Если не пусто — сервер выводит детерминированный client_id (на разных устройствах
    # с одинаковым name — общий профиль), приоритет выше claimed_client_id / поиска по отпечатку. None = анонимно
    # (откат к логике hashid/uuid; под фильтром allow_anonymous_user на сервере).
    user_name: str | None = None
    # P2-2.10: клиент сам сообщает версию xskill. Сервер пишет clients.client_version,
    # дашборд состояния подключений по этому помечает «отстаёт». Пустая строка = старый клиент не репортит.
    client_version: str = ""


class RegisterResponse(BaseModel):
    client_id: str
    # P2-2.2 (Q2a): dashboard-логин token, выданный при регистрации --name, печатается на стороне клиента один раз.
    # При анонимной регистрации — None (dashboard-вход завязан на идентификацию user_name).
    dashboard_token: str | None = None
    # Режим загрузки траекторий с сервера (allowlist / denylist); между клиентом и локальными настройками берётся более строгий.
    privacy_mode: str | None = None


class RoutingProposal(BaseModel):
    """Клиентское предложение маршрутизации атома (client-side cluster v1).

    Клиент после локального split'а прогоняет лёгкий LLM-роутер по каталогу
    существующих скиллов (catalog_block из /sync) и присылает предложения
    «атом → навык → weightscore». Сервер валидирует (навык существует,
    weightscore 1..10) и применяет к .candidates.yml; невалидные предложения
    игнорируются, атом без валидных предложений уходит в серверный TCA (fallback).
    Создание новых навыков — только серверный TCA.
    """
    skill_name: str
    weightscore: int = 0   # валидируется на сервере (1..10), не 422
    note: str = ""


class AtomDTO(BaseModel):
    """客户端随轨迹上传的原子（client-side split）。

    设计：docs/dev-plan/client-side-split-design.md。客户端在本地用 TaskAgent
    + 自己的 LLM 切好轨迹后把原子发来；服务端校验后导入 AtomTaskStore，
    绕过 split 队列（watcher 看到 last_offset=EOF 就不再烧 LLM）。

    ``ux_score`` принимается от клиента: его генерирует тот же TaskAgent
    (split), что переехал на клиент; сервер валидирует диапазон 1..10.
    ``clustered`` 有意缺席——只允许服务端 cluster-агент设置。
    """
    atom_id: str
    traj_id: str
    offset_start: int
    offset_end: int
    intent: str
    summary: str
    tags: list[str] = Field(default_factory=list)
    used_skills: list[str] = Field(default_factory=list)
    ux_score: int | None = None
    pre_atom_id: str | None = None
    post_atom_id: str | None = None
    context_prefix: str = ""
    raw_segment: str = ""
    routing_proposals: list[RoutingProposal] = Field(default_factory=list)


class UploadTrajectory(BaseModel):
    traj_id: str           # вида traj_cc_<project>_<sid8>, обязателен префикс traj_
    content: str           # полный markdown после редактирования (redact)
    sha256: str            # sha256 content — для дедупликации на стороне сервера
    model: str = ""        # Модель агент-а пользователя, создавшего эту траекторию (берётся из локального .json sidecar;
    #                        несёт только поле model, без cwd/query и прочих метаданных, не прошедших редактирование)
    harness: str = ""      # Coding agent пользователя, создавшего эту траекторию (harness, например claude_code /
    #                        codex / opencode); клиент определяет по локальному каталогу bridge.
    #                        Сервер по этому строит статистику «с группировкой по coding agent» вместо того, чтобы
    #                        помечать все team-загрузки сплошь как team_client.
    # --- client-side split (см. AtomDTO и design doc) ---
    atoms: list[AtomDTO] = Field(default_factory=list)
    split_v: int = 0       # 1 = клиент уже выполнил split локально; серверу следует импортировать atoms


class UploadRequest(BaseModel):
    trajectories: list[UploadTrajectory] = Field(default_factory=list)


class UploadRejection(BaseModel):
    traj_id: str
    reason: str


class UploadResponse(BaseModel):
    accepted: list[str] = Field(default_factory=list)
    rejected: list[UploadRejection] = Field(default_factory=list)


class SkillSlot(BaseModel):
    """client 应持有的一个 skill 槽位。side/sha 由 server 现算（pick_side + git 状态）。"""
    skill_name: str
    side: Side
    sha: str
    bucket: Bucket         # ranked = скользящее окно ux_score; recommended = позиция профиля SP3 (в SP1 — заглушка)
    source: SkillSource = "repo"
    display_name: str | None = None
    source_path: str | None = None


class SyncResponse(BaseModel):
    slots: list[SkillSlot] = Field(default_factory=list)   # ≤ skill_slots
    server_time: float
    # Выборочная установка клиентом: из slots берётся первые take_n; None = ставить все (совместимость со старыми клиентами)
    take_n: int | None = None
    server_slots: int | None = None
    # Возвращается каждый sync: если сервер сменил режим, клиент применит его в следующем цикле, переподключаться не нужно.
    privacy_mode: str | None = None
    # Каталог скиллов (тот же блок, что видит серверный TaskClusterAgent) —
    # для client-side routing proposals. Пусто — клиент не делает предложений.
    catalog_block: str = ""


class EditJobCompleteRequest(BaseModel):
    """Результат edit-job от клиента: изменённые/новые файлы + commit message."""
    files: dict[str, str] = Field(default_factory=dict)
    message: str = ""
    summary: str = ""


class EditJobFailRequest(BaseModel):
    reason: str = ""


class ClusterJobCompleteRequest(BaseModel):
    """Результат cluster-job: решения «атом → навык/новый навык»."""
    decisions: list[dict] = Field(default_factory=list)


class ClusterJobFailRequest(BaseModel):
    reason: str = ""

class DescOptCatalogRequest(BaseModel):
    """Запрос клиентского desc_opt: decoy-каталог для query (embedding на сервере)."""
    skill_name: str
    query: str

class GenerateJobCompleteRequest(BaseModel):
    """Результат клиентского GenerateAgent: навыки (файлы) + лог."""
    skills: dict[str, dict] = Field(default_factory=dict)
    log: str = ""


class GenerateJobFailRequest(BaseModel):
    reason: str = ""


class ClientActivityRequest(BaseModel):
    """Статус-хартбит клиента для дашборда «Конвейер»: занятость воркеров
    (split/edit/cluster/generate) — только счётчики и id выполняемых задач,
    без контента сессий. Неизвестные поля сервер отбрасывает (sanitize в
    team/server/client_activity.py), поэтому модель терпима к будущим
    версиям клиентов."""
    ts: float = 0.0
    split: dict = Field(default_factory=dict)
    edit: dict = Field(default_factory=dict)
    cluster: dict = Field(default_factory=dict)
    generate: dict = Field(default_factory=dict)


class PushEditResponse(BaseModel):
    branch: str            # user-staging/<client_id>
    ref_sha: str


class GenerateRequest(BaseModel):
    instruction: str
    names: list[str] = Field(default_factory=list)


class GenerateAccepted(BaseModel):
    job_id: str

