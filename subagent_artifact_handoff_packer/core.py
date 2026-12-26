"""Schema validation, raw log sanitization, artifact manifest checks, and budget capping."""
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_NOISY_PREFIX_RE = re.compile(r"^(?:\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\]]*\]?\s*)?(?:DEBUG|TRACE|VERBOSE)\b", re.I)
_SPINNER_RE = re.compile(r"^[\s⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏.|/\\-]+$")
_VALID_ROLES = {"input", "reference", "output", "upload"}


class HandoffPackError(ValueError):
    """Raised when handoff payloads fail schema, artifact, or budget constraints."""


@dataclass(frozen=True)
class ArtifactRef:
    """Typed artifact reference passed between orchestrator and subagent."""

    path: str
    role: str = "reference"
    description: str = ""
    must_exist: bool = False

    def __post_init__(self) -> None:
        if not self.path.strip():
            raise HandoffPackError("ArtifactRef.path cannot be empty")
        if self.role not in _VALID_ROLES:
            raise HandoffPackError(f"Invalid artifact role '{self.role}'; expected one of {sorted(_VALID_ROLES)}")


@dataclass(frozen=True)
class HandoffInput:
    """Raw orchestrator-to-subagent delegation specification."""

    task_id: str
    goal: str
    constraints: Tuple[str, ...] = ()
    acceptance_criteria: Tuple[str, ...] = ()
    context_notes: str = ""
    raw_logs: str = ""
    artifacts: Tuple[ArtifactRef, ...] = ()


@dataclass(frozen=True)
class HandoffBundle:
    """Validated, sanitized, budget-capped subagent handoff payload."""

    task_id: str
    goal: str
    constraints: Tuple[str, ...]
    acceptance_criteria: Tuple[str, ...]
    context_notes: str
    sanitized_logs: str
    artifacts: Tuple[Dict[str, Any], ...]
    byte_size: int
    estimated_tokens: int
    log_reduction_pct: float
    truncated_sections: Tuple[str, ...]
    bundle_sha256: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "constraints": list(self.constraints),
            "acceptance_criteria": list(self.acceptance_criteria),
            "context_notes": self.context_notes,
            "sanitized_logs": self.sanitized_logs,
            "artifacts": list(self.artifacts),
            "byte_size": self.byte_size,
            "estimated_tokens": self.estimated_tokens,
            "log_reduction_pct": round(self.log_reduction_pct, 2),
            "truncated_sections": list(self.truncated_sections),
            "bundle_sha256": self.bundle_sha256,
        }


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text.encode("utf-8")) / 4.0))


def strip_noisy_logs(raw_logs: str, max_lines: int = 40) -> Tuple[str, float]:
    """Strip ANSI codes, progress spinners, DEBUG/TRACE noise, and consecutive duplicates."""
    if not raw_logs:
        return "", 0.0

    cleaned_lines: List[str] = []
    prev_line: Optional[str] = None
    dup_count = 0

    for line in raw_logs.splitlines():
        no_ansi = _ANSI_RE.sub("", line).strip()
        if not no_ansi or _SPINNER_RE.match(no_ansi):
            continue
        if _NOISY_PREFIX_RE.match(no_ansi):
            continue
        if no_ansi == prev_line:
            dup_count += 1
            continue
        if dup_count > 0:
            cleaned_lines.append(f"... (repeated {dup_count}x)")
            dup_count = 0
        cleaned_lines.append(no_ansi)
        prev_line = no_ansi

    if dup_count > 0:
        cleaned_lines.append(f"... (repeated {dup_count}x)")

    if len(cleaned_lines) > max_lines:
        head = cleaned_lines[: max_lines // 3]
        tail = cleaned_lines[-(max_lines - len(head)) :]
        cleaned_lines = head + [f"... ({len(cleaned_lines) - max_lines} lines omitted) ..."] + tail

    out = "\n".join(cleaned_lines)
    orig_bytes = len(raw_logs.encode("utf-8"))
    out_bytes = len(out.encode("utf-8"))
    reduction = ((orig_bytes - out_bytes) / orig_bytes * 100.0) if orig_bytes > 0 else 0.0
    return out, max(0.0, reduction)


def _validate_artifacts(
    artifacts: Iterable[Any],
    workspace_root: Optional[str],
) -> Tuple[Dict[str, Any], ...]:
    root = Path(workspace_root) if workspace_root else None
    seen_paths = set()
    manifest: List[Dict[str, Any]] = []

    for item in artifacts:
        ref = item if isinstance(item, ArtifactRef) else ArtifactRef(**item)
        norm_path = ref.path.strip().replace("\\", "/")
        if norm_path in seen_paths:
            raise HandoffPackError(f"Duplicate artifact path in manifest: '{norm_path}'")
        seen_paths.add(norm_path)

        exists: Optional[bool] = None
        if root is not None:
            candidate = (root / norm_path) if not Path(norm_path).is_absolute() else Path(norm_path)
            exists = candidate.exists()
            if ref.must_exist and not exists:
                raise HandoffPackError(f"Required artifact does not exist: '{norm_path}'")
        elif ref.must_exist:
            exists = Path(norm_path).exists()
            if not exists:
                raise HandoffPackError(f"Required artifact does not exist: '{norm_path}'")

        manifest.append(
            {
                "path": norm_path,
                "role": ref.role,
                "description": ref.description.strip(),
                "exists": exists,
            }
        )
    return tuple(manifest)


def pack_handoff_bundle(
    handoff: Any,
    max_bytes: int = 8192,
    max_tokens: int = 2048,
    workspace_root: Optional[str] = None,
) -> HandoffBundle:
    """Validate, sanitize, and budget-cap a subagent handoff bundle."""
    if max_bytes < 256 or max_tokens < 64:
        raise HandoffPackError("max_bytes (>=256) and max_tokens (>=64) must allow core metadata")

    if isinstance(handoff, dict):
        arts = tuple(ArtifactRef(**a) if isinstance(a, dict) else a for a in handoff.get("artifacts", ()))
        inp = HandoffInput(
            task_id=str(handoff.get("task_id", "")),
            goal=str(handoff.get("goal", "")),
            constraints=tuple(handoff.get("constraints", ())),
            acceptance_criteria=tuple(handoff.get("acceptance_criteria", ())),
            context_notes=str(handoff.get("context_notes", "")),
            raw_logs=str(handoff.get("raw_logs", "")),
            artifacts=arts,
        )
    elif isinstance(handoff, HandoffInput):
        inp = handoff
    else:
        raise HandoffPackError("handoff must be a HandoffInput or dict")

    if not inp.task_id.strip() or not inp.goal.strip():
        raise HandoffPackError("Handoff requires non-empty task_id and goal")
    if not inp.acceptance_criteria:
        raise HandoffPackError("Handoff requires at least one acceptance criterion")

    manifest = _validate_artifacts(inp.artifacts, workspace_root)
    sanitized_logs, log_reduction = strip_noisy_logs(inp.raw_logs)
    context_notes = inp.context_notes.strip()
    truncated: List[str] = []

    def _serialize_candidate(notes: str, logs: str) -> bytes:
        payload = {
            "task_id": inp.task_id.strip(),
            "goal": inp.goal.strip(),
            "constraints": list(inp.constraints),
            "acceptance_criteria": list(inp.acceptance_criteria),
            "context_notes": notes,
            "sanitized_logs": logs,
            "artifacts": list(manifest),
        }
        return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")

    # Enforce strict byte & token caps by trimming lowest-priority sections first: logs -> notes
    raw_bytes = _serialize_candidate(context_notes, sanitized_logs)
    est_tokens = _estimate_tokens(raw_bytes.decode("utf-8"))

    if (len(raw_bytes) > max_bytes or est_tokens > max_tokens) and sanitized_logs:
        truncated.append("sanitized_logs")
        while sanitized_logs and (len(raw_bytes) > max_bytes or est_tokens > max_tokens):
            lines = sanitized_logs.splitlines()
            if len(lines) <= 1:
                sanitized_logs = sanitized_logs[: max(0, len(sanitized_logs) // 2)]
            else:
                sanitized_logs = "\n".join(lines[len(lines) // 3 :])
            raw_bytes = _serialize_candidate(context_notes, sanitized_logs)
            est_tokens = _estimate_tokens(raw_bytes.decode("utf-8"))

    if (len(raw_bytes) > max_bytes or est_tokens > max_tokens) and context_notes:
        truncated.append("context_notes")
        while context_notes and (len(raw_bytes) > max_bytes or est_tokens > max_tokens):
            context_notes = context_notes[: max(0, len(context_notes) - max(32, len(context_notes) // 3))].rstrip()
            raw_bytes = _serialize_candidate(context_notes, sanitized_logs)
            est_tokens = _estimate_tokens(raw_bytes.decode("utf-8"))

    if len(raw_bytes) > max_bytes or est_tokens > max_tokens:
        raise HandoffPackError(
            f"Core handoff metadata ({len(raw_bytes)}B / {est_tokens}t) exceeds cap ({max_bytes}B / {max_tokens}t)"
        )

    digest = hashlib.sha256(raw_bytes).hexdigest()
    return HandoffBundle(
        task_id=inp.task_id.strip(),
        goal=inp.goal.strip(),
        constraints=tuple(inp.constraints),
        acceptance_criteria=tuple(inp.acceptance_criteria),
        context_notes=context_notes,
        sanitized_logs=sanitized_logs,
        artifacts=manifest,
        byte_size=len(raw_bytes),
        estimated_tokens=est_tokens,
        log_reduction_pct=log_reduction,
        truncated_sections=tuple(truncated),
        bundle_sha256=digest,
    )
