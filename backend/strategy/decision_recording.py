"""cascade 决策录制与策略层查表复跑。

格式为 QuantCell 自有契约（不经 Rust ReplayDecisionBackend）：
PyCascadeLayer.decide 只返回 CascadeDecision，拿不到 S1 原始 DecisionResponse，
因此录制 decision 本体，复跑时在策略层按下标查表直出。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# ponytail: 运行期去重集合的上限。超长回测（>20 万 bar）下放弃运行期去重，
# 以「不再增长内存」优先；已存在条目的去重仍由启动时加载的集合保证。
_MAX_DEDUPE_FINGERPRINTS = 200_000


def request_fingerprint(state: dict, questions: dict) -> str:
    """state+questions 的规范化指纹（键排序、紧凑 JSON、UTF-8 原文）。

    录制与复跑共用同一实现，自洽无跨语言浮点风险；
    与 axon-llm fingerprint.rs 的 serde_json::to_string 规则等价，便于未来迁移。
    """
    canonical = json.dumps(
        {"state": state, "questions": questions},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def default_replay_dir() -> Path:
    """默认录制目录：backend/data/decision_replay（环境变量可重定向）"""
    override = os.environ.get("QUANTCELL_DECISION_REPLAY_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "data" / "decision_replay"


def worker_replay_path(worker_id: int | str) -> Path:
    """paper/testnet 决策录制文件路径（按 worker 命名，放在 worker/ 子目录）。

    单一真相源：strategy_manager 启动策略时写入、worker 决策端点读取，
    两侧都走本函数，避免文件名口径漂移。回测录制放在目录根（{task_id}.jsonl，
    uuid），与 worker/ 子目录物理隔离，目录膨胀后排查更清晰。同一 worker
    重启后继续追加同一文件（RecordingCascadeLayer 按 fingerprint 去重）。
    """
    return default_replay_dir() / "worker" / f"worker_{int(worker_id)}.jsonl"


def _iso8601_ns() -> str:
    """ISO 8601 纳秒精度时间戳（9 位小数，UTC）"""
    ns = time.time_ns()
    dt = datetime.fromtimestamp(ns // 1_000_000_000, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{ns % 1_000_000_000:09d}Z"


def make_decision_record(
    fingerprint: str,
    decision: dict,
    state: dict,
    questions: dict,
    decider: str,
    meta: dict | None = None,
) -> dict:
    """构造一行录制（cascade 与 RL 共用的单一 schema 真相源）。

    Worker 决策页/Drawer 按该结构渲染；新增录制来源必须复用本函数，
    否则字段口径漂移会让前端渲染空白。
    """
    record = {
        "fingerprint": fingerprint,
        "decision": decision,
        "state": state,
        "questions": questions,
        "ts": _iso8601_ns(),
        "_decider": decider,
    }
    if meta:
        record["meta"] = meta
    return record


def append_decision_record(
    path: str | Path,
    *,
    decision: dict,
    state: dict,
    questions: dict,
    decider: str,
    meta: dict | None = None,
) -> None:
    """追加一行录制（单次 open/append/flush）。

    ponytail: 供 RL 逐 bar 预测这类低频场景使用；cascade 逐 bar 高频写盘走
    RecordingCascadeLayer 的长生命周期句柄，未复用本函数以免多一次 syscall。
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    record = make_decision_record(request_fingerprint(state, questions), decision, state, questions, decider, meta)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def wrap_rl_predict(
    predict: Callable[[list[float]], float],
    *,
    path: str | Path,
    model_id: str,
    instrument_id: str = "",
) -> Callable[[list[float]], float]:
    """包装 RL predict：每次推理后按 cascade 同一 schema 追一条决策录制。

    RL host 直接调 `predict(obs) -> target_ratio`，没有 decision 对象；这里把
    目标仓位的变化方向映射成既有字段：target 相对上一次上升=buy、下降=sell、
    不变=hold，confidence 放目标仓位（0..1 的做多比例），原始观测窗口放 state。
    前端列表/Drawer 按 cascade 字段（action/confidence/source/_decider）渲染，
    故不新增顶层键，RL 专属信息（target_position/model_id）放 decision 本体。

    ponytail: 录制失败只告警，绝不影响交易主回路；每 bar 单次 open/flush 在
    ≥1m 周期下可忽略，若未来出现 tick 级 predict 再换长生命周期句柄。
    """
    last_target: float | None = None

    def recorded(obs: list[float]) -> float:
        nonlocal last_target
        target = float(predict(obs))
        try:
            if last_target is None:
                action = "buy" if target > 0.0 else "hold"
            elif target > last_target:
                action = "buy"
            elif target < last_target:
                action = "sell"
            else:
                action = "hold"
            decision = {
                "action": action,
                "confidence": target,
                "source": "rl",
                "target_position": target,
                "model_id": model_id,
            }
            state = {"instrument_id": instrument_id, "obs": list(obs)}
            append_decision_record(path, decision=decision, state=state, questions={}, decider=f"RL:{model_id}")
        except Exception as exc:  # 录制是旁路，任何错误都不能打断交易
            logger.warning(f"[rl] 决策录制失败（不影响交易）: model={model_id}, error={exc}")
        last_target = target
        return target

    return recorded


def _parse_line(line: str) -> dict | None:
    """跳过空行；脏行只告警不中断（新文件写入以本次为准）"""
    if not line.strip():
        return None
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        logger.warning(f"[cascade] 录制文件存在脏行，已跳过: {line[:80]}")
        return None
    if not isinstance(record, dict) or not isinstance(record.get("fingerprint"), str):
        logger.warning(f"[cascade] 录制条目缺 fingerprint，已跳过: {line[:80]}")
        return None
    return record


def load_record_by_seq(path: str | Path, seq: int, fingerprint: str) -> dict | None:
    """按行号取录制行并校验 fingerprint；未命中（越界/fingerprint 不匹配/脏行）返回 None。

    ponytail: 逐行流式扫描、命中即停（内存 O(单行)，万行毫秒级），不建索引文件；
    列表条目到详情靠 (_seq, fingerprint) 双保险，行内容错位会被 fingerprint 拦住。
    注意保持流式：P1 后原始输出让单文件膨胀至几十 MB，全文件 read_text 会放大单次请求内存。
    """
    if seq < 0:
        return None
    with Path(path).open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i > seq:
                return None
            if i == seq:
                record = _parse_line(line)
                if record is None or record.get("fingerprint") != fingerprint:
                    return None
                return record
    return None


def list_decisions_from_file(
    path: str | Path,
    max_rows: int | None = None,
    return_total: bool = False,
) -> list[dict] | tuple[list[dict], int]:
    """读录制 JSONL 为轻列表（decision 本体 + 定位键），保持文件顺序、不排序。

    max_rows 非 None 时只保留尾部最近 N 条有效决策；return_total 为 True 时
    同次遍历返回 (rows, 有效决策总数)。_seq 始终是原始文件行号，供详情定位。
    """
    p = Path(path)
    if not p.is_file():
        return ([], 0) if return_total else []

    buf: deque[dict] | None = deque(maxlen=max_rows) if max_rows is not None else None
    rows: list[dict] = []
    total = 0
    with p.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f):
            try:
                record = _parse_line(line)
                if record is None:
                    continue
                decision = record.get("decision")
                if not isinstance(decision, dict):
                    continue
                flat = dict(decision)
                flat["_seq"] = line_no
                flat["fingerprint"] = record.get("fingerprint")
                flat["_ts"] = record.get("ts")
                flat["_decider"] = record.get("_decider")
                meta = record.get("meta")
                if isinstance(meta, dict):
                    flat["_s1_model"] = meta.get("s1_model")
                    flat["_s2_model"] = meta.get("s2_model")
                if buf is None:
                    rows.append(flat)
                else:
                    buf.append(flat)
                total += 1
            except Exception:
                # 单行脏数据跳过，不中断整个列表读取
                continue

    if buf is not None:
        rows = list(buf)
    return (rows, total) if return_total else rows


class DecisionReplayTable:
    """fingerprint → 录制 decision 的只读查表（同指纹首条为准）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.is_file():
            msg = f"decision replay 记录不存在: {self.path}"
            raise FileNotFoundError(msg)
        self._records: dict[str, dict] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            record = _parse_line(line)
            if record:
                decision = record.get("decision")
                if isinstance(decision, dict):
                    self._records.setdefault(record["fingerprint"], decision)

    def lookup(self, fingerprint: str) -> dict | None:
        return self._records.get(fingerprint)

    def fingerprints(self) -> set[str]:
        """已加载的全部指纹（供录制侧复用，避免二次读同一文件）"""
        return set(self._records)

    def __len__(self) -> int:
        return len(self._records)


class RecordingCascadeLayer:
    """包装 cascade layer：每次决策写一行录制；s2_mode=replay 时用录制覆盖 fallback。"""

    def __init__(
        self,
        inner: Any,
        path: str | Path,
        s2_mode: str = "live",
        replay_table: DecisionReplayTable | None = None,
        meta: dict | None = None,
    ):
        self._inner = inner
        self.path = Path(path)
        self.s2_mode = s2_mode
        self._replay = replay_table
        # 录制来源标注（如 s1_api_host / s1_model）：不同 S1 服务对 confidence 的语义可能不同
        # （本地适配层用 answer_confidence，官方 laya-serve 用 1-归一化熵），
        # 落盘后可分辨新旧数据来源，避免跨来源比较门限分布
        self._meta = dict(meta or {})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 进程重启后继续写同一文件时，已存在的 fingerprint 不再重复落行；
        # 若调用方已加载 replay_table（同一文件），直接复用其指纹集合，避免二次读盘。
        # 仅在表与输出同文件时才能把表指纹视作「已落盘」：跨文件回放（旧录制源 →
        # 新输出）时，命中行对输出文件是新内容，若沿用表指纹会导致整行被静默丢弃，
        # _decider=回放 也无从标注
        if replay_table is not None and replay_table.path == self.path:
            self._seen: set[str] = replay_table.fingerprints()
        else:
            self._seen = set()
            if self.path.is_file():
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    record = _parse_line(line)
                    if record:
                        self._seen.add(record["fingerprint"])
        # 长生命周期句柄：回测逐 bar 写盘，避免每 bar open/close 的 syscall 开销
        self._writer: Any = None

    def decide(self, state: dict, questions: dict) -> dict:
        fp = request_fingerprint(state, questions)
        decision = self._inner.decide(state, questions)

        if self.s2_mode == "replay" and decision.get("source") == "fallback":
            recorded = self._replay.lookup(fp) if self._replay else None
            if recorded and recorded.get("source") == "fallback":
                decision = dict(recorded)
                decision["fallback_reason"] = f"{decision.get('fallback_reason') or 'fallback'}|s2_replay"
            else:
                logger.warning(f"[cascade] s2_replay_miss fingerprint={fp}，保留规则兜底结果")

        self._append(fp, state, questions, decision)
        return decision

    def _decider_of(self, decision: dict) -> str:
        """本次决策的实际决策者，写在 record 顶层（不进 decision 契约，
        不污染 Rust CascadeDecision 序列化与 ReplayTable 回放查表）。

        回放行只认 reason 的 |s2_replay 后缀：replay 装配时 S2 恒为 None、
        meta 恒无 s2_model，当年由谁决策无从知晓，标「回放」而不猜。
        """
        if decision.get("source") == "sdm_direct":
            s1 = self._meta.get("s1_model")
            return f"S1:{s1}" if s1 else "S1"
        if decision.get("source") == "fallback":
            if (decision.get("fallback_reason") or "").endswith("|s2_replay"):
                return "回放"
            s2 = self._meta.get("s2_model")
            return f"S2:{s2}" if s2 else "规则"
        return "—"

    def _append(self, fp: str, state: dict, questions: dict, decision: dict) -> None:
        if fp in self._seen:
            return
        if len(self._seen) < _MAX_DEDUPE_FINGERPRINTS:
            self._seen.add(fp)
        record = make_decision_record(fp, decision, state, questions, self._decider_of(decision), self._meta)
        # 模型原始输出由 Rust CascadeDecision 经 decision dict 带入；提到顶层游离存储，
        # 不留在 decision —— ReplayTable 回放查表时避免把大段原文一起回灌
        for key in ("s1_raw", "s2_raw", "s2_thinking"):
            value = decision.pop(key, None)
            if value:
                record[key] = value
        if self._writer is None:
            self._writer = self.path.open("a", encoding="utf-8")
        self._writer.write(json.dumps(record, ensure_ascii=False) + "\n")
        # 每行 flush：审计/复跑依赖落盘，崩溃最多丢当前这一行
        self._writer.flush()

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    def __del__(self) -> None:
        # __init__ 中途抛错时 _writer 可能未建立，用 getattr 防御
        writer = getattr(self, "_writer", None)
        if writer is not None:
            writer.close()
