"""Shared tool request schemas for MCP and both daemon paths."""

from collections.abc import Mapping
from datetime import date
from .config import is_valid_path_component
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .errors import WriteError
from .models import PinMode


LIFECYCLE_GUIDE = (
    "active 表示当前生效中（不以最近是否常聊为准，进行中事项与仍适用的人格、偏好、配置和规则均保持 active）；"
    "paused 表示暂时搁置，completed 表示已结束，archived 表示归档。"
)


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _BootArguments(_Arguments):
    refresh: bool = Field(default=False, description="默认读缓存；传 true 先核对磁盘改动再重建简报。")


_SharedReference = Annotated[str, StringConstraints(pattern=r"\S")]


class _Range(_Arguments):
    topics: list[_SharedReference] = Field(
        default_factory=list, min_length=1,
        description="仅返回所列主题的直接成员明细（支持实体主题 ID 或虚拟主题 topic_id）。",
    )
    folder: str | None = Field(None, description="按顶层目录名过滤（如 00_Topics、02_Notes、03_Journal）。")
    status: list[Literal["active", "paused", "completed", "archived"]] = Field(
        default_factory=list, min_length=1, description="按生命周期状态过滤；省略则包含全部状态。",
    )
    date_from: str | None = Field(None, description="起始事件日 YYYY-MM-DD（含）。按事件日/区间相交过滤，排除无日期记忆。")
    date_to: str | None = Field(None, description="结束事件日 YYYY-MM-DD（含）。按事件日/区间相交过滤，排除无日期记忆。")
    offset: int = Field(default=0, ge=0, description="分页偏移量；续页时原样传入返回 next 中的 offset。")
    scope: Literal["all", "self", "shared"] | None = Field(
        None, description="来源范围：默认 all（本库与已授权共享）；method='vector' 时默认且仅支持 self。",
    )
    owner: _SharedReference | None = Field(
        None, description="限定单一共享来源 ID（不可与 scope='self' 同用；共享续页必填）。",
    )

    @model_validator(mode="after")
    def check_range(self):
        if self.folder is not None and not is_valid_path_component(self.folder):
            raise ValueError("请填写一个顶层文件夹名")
        for day in (self.date_from, self.date_to):
            if day is not None and date.fromisoformat(day).isoformat() != day:
                raise ValueError("日期请用 YYYY-MM-DD")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("开始日期不能晚于结束日期")
        if self.owner and self.scope == "self":
            raise ValueError("共享来源不能与 self 同用")
        if self.offset and self.scope == "shared" and not self.owner:
            raise ValueError("共享续页请指定 owner")
        return self


class _BrowseArguments(_Range):
    include_meta: bool = Field(False, description="整理时可展开实体的目录、维护日、重要度、常驻档位及主题的分组和类型。")
    topics_only: bool | None = Field(None, description=(
        "省略时：无筛选仅列主题（含虚拟主题），有筛选则列匹配项；"
        "false 无筛选也列全部明细（含未归类记忆）；true 仅列主题，不可与 topics 同用。"
    ))
    top_k: int = Field(default=100, ge=1, description="单页返回条数上限（默认 100）。")

    @model_validator(mode="after")
    def check_topics(self):
        if self.topics_only and self.topics:
            raise ValueError('列主题用 {"topics_only":true}，看成员用 {"topics":["T01"]}，请分开调用')
        return self


class _RecallArguments(_Range):
    queries: list[_SharedReference] = Field(min_length=1, description="检索词或自然描述（至少一项），每篇按最佳匹配计分。")
    method: Literal["keyword", "vector"] = Field(
        default="keyword",
        description="默认 keyword 按词查（本库与共享）；措辞不同需按大意找时传 vector（仅查本库）。",
    )
    vector_page: _SharedReference | None = Field(None, description="仅 method='vector' 续页时原样传入 next 中的分页令牌。")
    context_hints: list[str] = Field(
        default_factory=list,
        description="辅助语境词，仅在已命中候选中调权（匹配父主题标题亦加权），不单独扩大召回。",
    )
    active_files: list[str] = Field(
        default_factory=list,
        description="关联外部笔记路径（相对 vault_dir 或其下绝对路径），召回引用该文件的记忆。",
    )
    intent: Literal["auto", "current", "history"] = Field(
        default="auto",
        description="排序偏好：auto 适度压低已有后续更新的旧篇；current 优先最新更新；history 不因更新降权，保留历史排序。",
    )
    top_k: int = Field(default=8, ge=1, description="每来源单页返回条数上限（默认 8）。")

    @model_validator(mode="after")
    def check_page(self):
        if self.vector_page and self.method != "vector":
            raise ValueError("vector_page 仅用于 method='vector' 的续页")
        return self


class _ReadArguments(_Arguments):
    node_id: str = Field(description="目标记忆编号。浏览或检索命中用 node_id，关联卡片和成员表用 id。")
    section_idx: int | None = Field(None, description="按小节序号只读单节（从 0 开始，可来自搜索片段）；与 section 二选一。")
    section: str | None = Field(None, description="按小节标题只读单节（重名时改用 section_idx）；与 section_idx 二选一。")
    owner: _SharedReference | None = Field(
        default=None,
        description="共享记忆的来源 ID；读取共享命中或沿其内部链接跳转时必须原样传入，省略则只读本库。",
    )


class _ChangeContext(_Arguments):
    round_id: str = Field(min_length=1, max_length=128, description="本轮 Dreaming 唯一编号。")
    item_id: str = Field(min_length=1, max_length=128, description="单条整理事项编号，同一事项跨多次调用沿用同一编号。")
    reason: str = Field(min_length=1, max_length=1000, description="本次改动理由。")
    evidence: list[str] = Field(default_factory=list, max_length=64, description="可选，支撑该判断的本库证据 node_id 列表。")


_Relation = Literal["updates", "extends", "derives", "caused_by", "succeeds_topic"]
_TargetIDs = Annotated[list[_SharedReference], Field(min_length=1)]
_RelationTargets = Annotated[dict[_Relation, _TargetIDs], Field(min_length=1)]


class _WriteArguments(_Arguments):
    change: _ChangeContext | None = Field(
        None,
        description="仅 Dreaming 整理写入时附带，用于工作台按事项审查与撤回；日常写入省略。",
    )
    mode: Literal["create", "append", "patch", "update"] = Field(
        description="操作模式：create 新建；append 末尾追加；patch 唯一局部替换；update 改元数据或整篇替换正文。",
    )
    folder: str | None = Field(None, description="仅 create 可用。默认 03_Journal；新建主题传 00_Topics。")
    sub_folder: str | None = Field(None, description="仅 create 且非主题目录可用；按月归档目录须匹配 YYYY-MM。")
    node_id: str | None = Field(None, description="create 时可选（省略自动生成）；编辑模式必填。")
    title: str | None = Field(None, description="标题（create 必填）。改标题保留原路径，若正文首行同题，可用 patch 同时替换该行。")
    content: str | None = Field(
        None,
        description="正文（create 必填且不能仅含标题；append 必填且不能是空白；update 传入则整篇替换正文，省略则仅改元数据；patch 不可传）。",
    )
    old_text: str | None = Field(None, description="仅 patch 必填：正文中须唯一匹配的原文片段。")
    new_text: str | None = Field(None, description="仅 patch 必填：用于替换 old_text 的新文本。")
    group: str | None = Field(None, description="仅主题（00_Topics）可用的分组名。")
    module_type: str | None = Field(
        None,
        description=(
            "仅主题可用，影响回忆时的近因权重。"
            "新建主题时可从 memory_manage(action='list_modules') 选明确贴合的 type_id；"
            "不确定请省略以默认使用 general（通用主题），正文模板可选。"
        ),
    )
    status: Literal["active", "paused", "completed", "archived"] | None = Field(default=None, description=LIFECYCLE_GUIDE)
    pinned: Literal[False] | PinMode | None = Field(
        None,
        description="唤醒常驻档位：false 不常驻；pinned 唤醒摘要常驻；core 唤醒全文常驻。归档不会自动取消常驻。",
    )
    topics: list[str] | None = Field(
        None,
        description="仅明细可用（主题不可嵌套）。完整所属主题 ID 列表（整表替换，未知 ID 形成虚拟主题）；仅增删归属优先用 memory_manage(action='topic_retag')。",
    )
    summary: str | None = Field(None, description="一句话结论与适用情境（create 必填）。")
    keywords: list[str] | None = Field(None, description="全部关键词，含别名、常用说法及唤醒关键词（create 必填；整表替换）。只删关键词时同步取消展示。")
    glossary_terms: list[str] | None = Field(
        None, description="唤醒时展示的关键词子集（整表替换）。未归档时在简报中展示。新增的词自动补入 keywords，传 [] 只取消展示。",
    )
    importance: int | None = Field(default=None, description="重要度（1–5 整数）。")
    date: str | None = Field(
        None,
        description="事件日 YYYY-MM-DD 或区间 start..end。create 省略默认今天。编辑时事件日未变请省略，实际改动才刷新 updated。",
    )
    note_refs: list[str] | None = Field(None, description="关联外部笔记路径列表（整表替换）。")
    add_relations: _RelationTargets | None = Field(
        None, description='编辑时按类型补充本篇指向的目标 ID，如 {"derives":["E09"]}。保留原有关系，同类不可同时整表替换。',
    )
    remove_relations: _RelationTargets | None = Field(
        None, description='编辑时仅移除指定关系，如 {"derives":["E02"]}。同一关系不可同时增删。',
    )
    updates: list[str] | None = Field(None, description="被本篇变更的旧记忆 ID 列表（整表替换，不可指向自己）。")
    extends: list[str] | None = Field(None, description="本篇补充并存的原记忆 ID 列表（整表替换）。")
    derives: list[str] | None = Field(None, description="本篇认识所依据的材料 ID 列表（整表替换）。")
    caused_by: list[str] | None = Field(None, description="导致本篇事件的原因记忆 ID 列表（整表替换）。")
    succeeds_topic: list[str] | None = Field(None, description="仅主题可用：被本主题承接的退役旧主题 ID 列表（整表替换）。")
    allow_shrink: bool = Field(default=False, description="仅 update 整篇替换正文时用：受保护目录大幅缩减正文需显式传 true。")
    expected_hash: str | None = Field(
        default=None,
        description="编辑模式必填：传入最近一次本库 memory_read 的 expected_hash（同 content_hash）；冲突先重读。",
    )
    request_id: str | None = Field(
        None,
        description="仅 create 可选的幂等重试键；投递结果不明时用完全相同参数重放以防重复创建。",
    )


_ManageAction = Literal["trash", "trash_list", "trash_read", "trash_restore", "audit", "list_modules", "topic_merge", "topic_retag", "topic_group", "dream_digest", "dream_finish"]


class _ManageArguments(_Arguments):
    recent_rounds: int | None = Field(
        None, ge=1, le=3,
        description="[dream_digest] 按需附最近 1–3 轮标记过的改动，含事项、篇目编号和撤回情况。已核实但未改动的篇目不计。",
    )
    change: _ChangeContext | None = Field(
        None,
        description="[Dreaming 改动] 整理期间会改动本库记忆时附带，用于工作台按事项审查与撤回；日常管理省略。",
    )
    action: _ManageAction = Field(
        description="管理动作：list_modules/audit（诊断）；topic_retag/topic_group/topic_merge（主题批处理）；trash/trash_list/trash_read/trash_restore（回收站）；dream_digest/dream_finish（整理）。",
    )
    node_id: str | None = Field(None, description="[trash] 要移入回收站的本库记忆 ID。")
    entry_id: str | None = Field(None, description="[trash_read / trash_restore] 回收记录 ID。")
    reason: str | None = Field(None, description="[trash] 移入回收站的理由；Dreaming 期间省略则默认取 change.reason。")
    successor: str | None = Field(None, description="[trash] 可选，本库中用于承接该篇的另一篇 ID。")
    request_id: str | None = Field(None, min_length=1, description="[trash / trash_restore] 可选请求号。未收到回执时用原号和完全相同的参数重试。")
    query: str | None = Field(None, description="[trash_list] 按 ID 或标题子串过滤。")
    offset: int | None = Field(None, ge=0, description="[trash_list / trash_read] 分页偏移量，按返回的 next_offset 传入续页。")
    tx_id: str | None = Field(None, description="[audit] 可选，仅查单笔事务状态时传入。")
    source_topic: str | None = Field(None, description="[topic_merge] 被合并并归档的源主题 ID。")
    target_topic: str | None = Field(None, description="[topic_merge] 承接成员的目标主题 ID。")
    topic_ids: list[str] | None = Field(None, description="[topic_group] 待设置分组的主题 ID 列表。")
    node_ids: list[str] | None = Field(None, description="[topic_retag] 待调整主题归属的明细 ID 列表。")
    add_topics: list[str] | None = Field(None, description="[topic_retag] 要新增挂载的实体主题 ID 列表（不可与 remove_topics 重叠）。")
    remove_topics: list[str] | None = Field(None, description="[topic_retag] 要移除挂载的主题 ID 列表（不可与 add_topics 重叠）。")
    group: str | None = Field(None, description="[topic_group] 要设置的分组名（传空串可清空）。")
    expected_hash: str | None = Field(None, description="[trash / trash_restore] 必填。移入传本库原文的 expected_hash，恢复传回收记录的 content_hash。")
    expected_hashes: dict[str, str] | None = Field(default=None, description=(
        "[topic_retag / topic_group / topic_merge] 受影响各本库记忆 ID 到 content_hash 的映射；"
        "topic_merge 须覆盖两主题及 source_topic 当前全部成员，冲突时先重查成员与原文。"
    ))
    guide_version: str | None = Field(
        None, pattern="^[0-9a-f]{64}$",
        description="[dream_finish] 必填，传入本轮 dream_digest 返回的 skill.version。",
    )
    processed: dict[str, str] | None = Field(
        None,
        description="[dream_finish] 必填，本轮确实精读核实过的本库 ID 到最终 content_hash 的映射（不含未读、已回收或共享项）。",
    )


TOOL_ARGUMENTS: dict[str, type[_Arguments]] = {
    "memory_boot": _BootArguments,
    "memory_browse": _BrowseArguments,
    "memory_recall": _RecallArguments,
    "memory_read": _ReadArguments,
    "memory_write": _WriteArguments,
    "memory_manage": _ManageArguments,
}
MANAGEMENT_ACTIONS = frozenset(get_args(_ManageAction))


def validate_arguments(tool: str, arguments: Mapping[str, object]) -> dict:
    model = TOOL_ARGUMENTS.get(tool)
    if model is None:
        raise WriteError("unknown_tool", "未知的 EchoMemo 工具")
    try:
        return model.model_validate(arguments).model_dump(exclude_unset=True)
    except ValidationError as error:
        issues = error.errors(include_url=False, include_context=False, include_input=False)
        first = issues[0]
        message = ".".join(map(str, first["loc"])) + " " + first["msg"]
        if tool == "memory_write" and "layer" in arguments:
            message = "移除 layer。新建主题用 folder=00_Topics，普通记忆可省略 folder。编辑按 node_id 定位。"
        if tool in ("memory_recall", "memory_browse"):
            if "include_completed" in arguments:
                message = '请移除 include_completed。原 false 改用 status=["active","paused"]。'
            elif "catalog" in arguments or "layer" in arguments or first["loc"][:1] == ("queries",):
                message = '用 memory_browse({}) 列主题，传 topics 看成员，传 topics_only=false 展开目录。搜索用 memory_recall({"queries":["名字"]})，移除 catalog 和 layer。'
        raise WriteError("invalid_arguments", message.strip(),
                         issues=issues) from error
