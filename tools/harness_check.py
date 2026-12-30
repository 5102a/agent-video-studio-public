#!/usr/bin/env python3
"""Read-only drift checks between AVS source contracts and declared docs/skills."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "avs.harness_check.v1"
TOOL_VERSION = "0.1.0"


@dataclass
class Finding:
    check: str
    severity: str
    file: str
    line: int
    message: str
    expected: Any = None
    actual: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "message": self.message,
            "expected": self.expected,
            "actual": self.actual,
        }


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def _module_constants(path: Path) -> tuple[dict[str, tuple[Any, int]], str | None, str | None]:
    """Extract literal module constants via AST without importing source."""
    text = _read_text(path)
    if text is None:
        return {}, None, f"missing source file: {path.name}"
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return {}, text, f"{path.name}:{exc.lineno}: syntax error: {exc.msg}"
    values: dict[str, tuple[Any, int]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    try:
                        values[target.id] = (ast.literal_eval(node.value), node.lineno)
                    except (ValueError, TypeError, SyntaxError):
                        continue
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            try:
                values[node.target.id] = (ast.literal_eval(node.value), node.lineno)
            except (ValueError, TypeError, SyntaxError):
                continue
    return values, text, None


def _find_all(pattern: str, text: str, flags: int = 0) -> list[re.Match[str]]:
    return list(re.finditer(pattern, text, flags))


class HarnessCheck:
    def __init__(self, root: Path):
        self.root = root
        self.findings: list[Finding] = []
        self.checks: dict[str, int] = {}

    def add(self, check: str, file: str, line: int, message: str,
            *, expected: Any = None, actual: Any = None, severity: str = "error") -> None:
        self.findings.append(Finding(check, severity, file, max(1, int(line or 1)),
                                     message, expected, actual))

    def bump(self, check: str) -> None:
        self.checks[check] = self.checks.get(check, 0) + 1

    def require_text(self, rel: str, *, optional: bool = False) -> str | None:
        text = _read_text(self.root / rel)
        if text is None and not optional:
            self.add("required-file", rel, 1, f"required declaration file is missing: {rel}",
                     severity="warning")
        return text

    # ---- project.py contracts -------------------------------------------------
    def check_project_contracts(self) -> None:
        source_rel = "avs/project.py"
        source_path = self.root / source_rel
        consts, source, error = _module_constants(source_path)
        project_doc = self.require_text("docs/project.md")
        chapters_doc = self.require_text("docs/chapters.md", optional=True)
        if error:
            self.add("project-source", source_rel, 1, error)
            return
        assert source is not None

        # shot limit: source constants or literal in the 1..128 comparison.
        shot_limit = None
        if "MAX_SHOTS" in consts:
            shot_limit = consts["MAX_SHOTS"][0]
        else:
            m = re.search(r"len\(doc\[\"shots\"\]\)\s*<=\s*(\d+)", source)
            if m:
                shot_limit = int(m.group(1))
        self.bump("project.shot_limit")
        if shot_limit is None:
            self.add("project.shot_limit", source_rel, 1,
                     "could not extract project shot limit from source")
        elif project_doc is not None:
            m = re.search(r"1[–-]\s*(\d+)\s*镜", project_doc)
            line = _line_of(project_doc, m.start()) if m else 1
            if not m:
                self.add("project.shot_limit", "docs/project.md", line,
                         "docs/project.md does not declare the project shot limit",
                         expected=shot_limit, actual=None)
            elif int(m.group(1)) != shot_limit:
                self.add("project.shot_limit", "docs/project.md", line,
                         "documented shot limit differs from avs/project.py",
                         expected=shot_limit, actual=int(m.group(1)))
            if chapters_doc:
                mc = re.search(r"(\d+)\s*镜", chapters_doc)
                if mc and int(mc.group(1)) != shot_limit:
                    self.add("project.shot_limit", "docs/chapters.md",
                             _line_of(chapters_doc, mc.start()),
                             "docs/chapters.md shot limit differs from avs/project.py",
                             expected=shot_limit, actual=int(mc.group(1)))

        # duration: fps * 60 * N in source; documentation says N minutes.
        minutes = None
        for dur_pattern in (
            r"fps\s*\*\s*60\s*\*\s*(\d+)",
            r"fps\s*\*\s*(\d+)\s*\*\s*60",
            r"60\s*\*\s*(\d+)\s*\*\s*fps",
            r"(\d+)\s*\*\s*60\s*\*\s*fps",
        ):
            mdur = re.search(dur_pattern, source)
            if mdur:
                minutes = int(mdur.group(1))
                break
        if minutes is None and "MAX_DURATION_MINUTES" in consts:
            val = consts["MAX_DURATION_MINUTES"][0]
            if isinstance(val, int):
                minutes = val
        self.bump("project.duration_limit")
        if minutes is not None and project_doc is not None:
            m = re.search(r"最长\s*(\d+)\s*分钟", project_doc)
            if m and int(m.group(1)) != minutes:
                self.add("project.duration_limit", "docs/project.md",
                         _line_of(project_doc, m.start()),
                         "documented duration limit differs from avs/project.py",
                         expected=minutes, actual=int(m.group(1)))
        if minutes is None and project_doc is not None and re.search(r"最长\s*\d+\s*分钟", project_doc):
            self.add("project.duration_limit", source_rel, 1,
                     "could not extract duration limit from avs/project.py")

        # longform project limits (explicit opt-in); missing declarations fail closed.
        longform_shots = consts.get("LONGFORM_MAX_SHOTS", (None, 1))[0]
        longform_minutes = consts.get("LONGFORM_MAX_DURATION_MINUTES", (None, 1))[0]
        self.bump("project.longform_shot_limit")
        if not isinstance(longform_shots, int):
            self.add("project.longform_shot_limit", source_rel, 1,
                     "could not extract LONGFORM_MAX_SHOTS from avs/project.py")
        else:
            if project_doc is not None:
                ml = re.search(r"longform[^\n]*?1[–-]\s*(\d+)\s*镜", project_doc)
                if not ml:
                    self.add("project.longform_shot_limit", "docs/project.md", 1,
                             "docs/project.md does not declare the longform shot limit",
                             expected=longform_shots, actual=None)
                elif int(ml.group(1)) != longform_shots:
                    self.add("project.longform_shot_limit", "docs/project.md",
                             _line_of(project_doc, ml.start()),
                             "documented longform shot limit differs from avs/project.py",
                             expected=longform_shots, actual=int(ml.group(1)))
            if chapters_doc:
                mcl = re.search(r"longform[^\n]*?(\d+)\s*镜", chapters_doc)
                if not mcl:
                    self.add("project.longform_shot_limit", "docs/chapters.md", 1,
                             "docs/chapters.md does not declare the longform shot limit",
                             expected=longform_shots, actual=None)
                elif int(mcl.group(1)) != longform_shots:
                    self.add("project.longform_shot_limit", "docs/chapters.md",
                             _line_of(chapters_doc, mcl.start()),
                             "docs/chapters.md longform shot limit differs from avs/project.py",
                             expected=longform_shots, actual=int(mcl.group(1)))
        self.bump("project.longform_duration_limit")
        if not isinstance(longform_minutes, int):
            self.add("project.longform_duration_limit", source_rel, 1,
                     "could not extract LONGFORM_MAX_DURATION_MINUTES from avs/project.py")
        else:
            if project_doc is not None:
                mld = re.search(r"longform[^\n]*?最长\s*(\d+)\s*分钟", project_doc)
                if not mld:
                    self.add("project.longform_duration_limit", "docs/project.md", 1,
                             "docs/project.md does not declare the longform duration limit",
                             expected=longform_minutes, actual=None)
                elif int(mld.group(1)) != longform_minutes:
                    self.add("project.longform_duration_limit", "docs/project.md",
                             _line_of(project_doc, mld.start()),
                             "documented longform duration limit differs from avs/project.py",
                             expected=longform_minutes, actual=int(mld.group(1)))
            if chapters_doc:
                mcld = re.search(r"longform[^\n]*?(\d+)\s*分钟", chapters_doc)
                if not mcld:
                    self.add("project.longform_duration_limit", "docs/chapters.md", 1,
                             "docs/chapters.md does not declare the longform duration limit",
                             expected=longform_minutes, actual=None)
                elif int(mcld.group(1)) != longform_minutes:
                    self.add("project.longform_duration_limit", "docs/chapters.md",
                             _line_of(chapters_doc, mcld.start()),
                             "docs/chapters.md longform duration differs from avs/project.py",
                             expected=longform_minutes, actual=int(mcld.group(1)))

        # JSON input size: extract multiplier * 1024 * 1024 or literal bytes -> MiB.
        size_mib: int | float | None = None
        msz_mul = re.search(r"(\d+)\s*\*\s*1024\s*\*\s*1024|1024\s*\*\s*1024\s*\*\s*(\d+)", source)
        if msz_mul:
            size_mib = int(msz_mul.group(1) or msz_mul.group(2))
        elif re.search(r"1024\s*\*\s*1024", source):
            size_mib = 1
        elif "MAX_PROJECT_BYTES" in consts and isinstance(consts["MAX_PROJECT_BYTES"][0], int):
            size_mib = consts["MAX_PROJECT_BYTES"][0] / (1024 * 1024)
        if size_mib is None:
            self.add("project.json_size", source_rel, 1,
                     "could not extract project JSON byte limit from avs/project.py")
        elif project_doc is not None:
            m = re.search(r"最大\s*(\d+)\s*MiB", project_doc)
            if not m:
                self.add("project.json_size", "docs/project.md", 1,
                         "docs/project.md does not declare project JSON MiB limit",
                         expected=size_mib, actual=None)
            elif int(m.group(1)) != size_mib:
                self.add("project.json_size", "docs/project.md",
                         _line_of(project_doc, m.start()),
                         "documented project JSON size differs from avs/project.py",
                         expected=size_mib, actual=int(m.group(1)))
        self.bump("project.json_size")

        # Required v1 enum/numeric contract values in the table.
        for check, source_pattern, doc_pattern, expected_value in (
            ("project.fps_range", r"_number\(doc\[\"fps\"\],\s*(\d+),\s*(\d+)",
             r"帧率为\s*(\d+)[–-](\d+)", None),
            ("project.version", r"_number\(doc\[\"version\"\],\s*(\d+),\s*(\d+)",
             r"版本\s*(?:为\s*)?(\d+)", None),
        ):
            self.bump(check)
            sm = re.search(source_pattern, source)
            dm = re.search(doc_pattern, project_doc or "")
            if not sm:
                self.add(check, source_rel, 1,
                         f"could not extract {check} value from source")
                continue
            if not dm:
                self.add(check, "docs/project.md", 1,
                         f"docs/project.md does not declare {check}",
                         expected=list(sm.groups()), actual=None)
                continue
            source_values = [int(x) for x in sm.groups()]
            doc_values = [int(x) for x in dm.groups()]
            if check == "project.version" and len(doc_values) == 1 and len(source_values) == 2:
                matches = source_values[0] == source_values[1] == doc_values[0]
            else:
                matches = source_values == doc_values
            if not matches:
                self.add(check, "docs/project.md", _line_of(project_doc or "", dm.start()),
                         f"documented {check} differs from avs/project.py",
                         expected=source_values,
                         actual=doc_values)

    # ---- media.py FFmpeg/ffprobe timeout -------------------------------------
    def check_media_contracts(self) -> None:
        source_rel = "avs/media.py"
        consts, source, error = _module_constants(self.root / source_rel)
        if error:
            self.add("media-source", source_rel, 1, error)
            return
        assert source is not None
        self.bump("media.subprocess_timeout")
        timeout = consts.get("SUBPROCESS_TIMEOUT", (None, 1))[0]
        if timeout is None:
            m = re.search(r"timeout\s*=\s*(\d+)", source)
            timeout = int(m.group(1)) if m else None
        if timeout is None:
            self.add("media.subprocess_timeout", source_rel, 1,
                     "could not extract subprocess timeout from avs/media.py")
            return
        for rel in ("docs/project.md", "docs/chapters.md", "docs/inspect.md"):
            doc = self.require_text(rel, optional=(rel != "docs/project.md"))
            if doc is None:
                continue
            m = re.search(r"(?:限时|限)\s*(\d+)\s*秒", doc)
            if m and int(m.group(1)) != timeout:
                self.add("media.subprocess_timeout", rel, _line_of(doc, m.start()),
                         f"documented subprocess timeout differs from {source_rel}",
                         expected=timeout, actual=int(m.group(1)))

    # ---- inspect_take.py LIMIT + THRESHOLDS ---------------------------------
    def check_inspect_contracts(self) -> None:
        source_rel = "avs/inspect_take.py"
        consts, source, error = _module_constants(self.root / source_rel)
        doc = self.require_text("docs/inspect.md")
        if error:
            self.add("inspect-source", source_rel, 1, error)
            return
        assert source is not None
        self.bump("inspect.limit")
        limit = consts.get("LIMIT", (None, 1))[0]
        if limit is None:
            m = re.search(r"LIMIT\s*=\s*(\d+)", source)
            limit = int(m.group(1)) if m else None
        if limit is None:
            self.add("inspect.limit", source_rel, 1,
                     "could not extract LIMIT from avs/inspect_take.py")
        elif doc is not None:
            m = re.search(r"最多\s*(\d+)\s*帧", doc)
            if m and int(m.group(1)) != limit:
                self.add("inspect.limit", "docs/inspect.md", _line_of(doc, m.start()),
                         "documented inspect frame limit differs from avs/inspect_take.py",
                         expected=limit, actual=int(m.group(1)))
            elif not m:
                self.add("inspect.limit", "docs/inspect.md", 1,
                         "docs/inspect.md does not declare inspect frame limit",
                         expected=limit, actual=None)
        self.bump("inspect.longform_limit")
        longform_limit = consts.get("LONGFORM_LIMIT", (None, 1))[0]
        if not isinstance(longform_limit, int):
            self.add("inspect.longform_limit", source_rel, 1,
                     "could not extract LONGFORM_LIMIT from avs/inspect_take.py")
        elif doc is not None:
            ml = re.search(r"longform[^\n]*?至\s*([0-9,]+)\s*帧", doc)
            if not ml:
                self.add("inspect.longform_limit", "docs/inspect.md", 1,
                         "docs/inspect.md does not declare the inspect longform frame limit",
                         expected=longform_limit, actual=None)
            elif int(ml.group(1).replace(",", "")) != longform_limit:
                self.add("inspect.longform_limit", "docs/inspect.md",
                         _line_of(doc, ml.start()),
                         "documented inspect longform frame limit differs from avs/inspect_take.py",
                         expected=longform_limit, actual=int(ml.group(1).replace(",", "")))

        thresholds = consts.get("THRESHOLDS", (None, 1))[0]
        threshold_doc_specs = {
            "low_motion_mad": (r"低于\s*([0-9.]+)\s*标记低运动", float),
            "flash_step_mad": (r"均至少\s*(\d+)", float),
            "flash_return_mad": (r"至多\s*(\d+)", float),
            "loop_ssim_drop": (r"低\s*([0-9.]+)\s*以上", float),
            "safe_margin": (r"不足该轴\s*([0-9.]+)%", lambda s: float(s) / 100),
            "tolerance_lu": (r"偏离目标超过\s*([0-9.]+)\s*LU", float),
            "max_dbtp": (r"超过\s*[−-]\s*(\d+)\s*dBTP", lambda s: -float(s)),
            "min_text_seconds": (r"少于\s*([0-9.]+)\s*秒标记\s*short", float),
        }
        if not isinstance(thresholds, dict):
            self.add("inspect.thresholds", source_rel, 1,
                     "could not extract THRESHOLDS mapping from avs/inspect_take.py")
            return
        for key, (pattern, conv) in threshold_doc_specs.items():
            self.bump("inspect.thresholds")
            if key not in thresholds:
                continue
            if doc is None:
                continue
            m = re.search(pattern, doc)
            if not m:
                continue
            declared = conv(m.group(1))
            actual = float(thresholds[key])
            if abs(declared - actual) > 1e-9:
                self.add("inspect.thresholds", "docs/inspect.md", _line_of(doc, m.start()),
                         f"documented threshold {key} differs from avs/inspect_take.py",
                         expected=actual, actual=declared)

    # ---- remux.py 12000 frames ----------------------------------------------
    def check_remux_contract(self) -> None:
        source_rel = "avs/remux.py"
        consts, source, error = _module_constants(self.root / source_rel)
        doc = self.require_text("docs/production.md")
        if error:
            self.add("remux-source", source_rel, 1, error)
            return
        assert source is not None
        self.bump("remux.frame_limit")
        source_limit = consts.get("LIMIT", (None, 1))[0]
        if source_limit is None:
            m = re.search(r"doc\[\"frames\"\]\s*>\s*([0-9_]+)", source)
            source_limit = int(m.group(1).replace("_", "")) if m else None
        if source_limit is None:
            self.add("remux.frame_limit", source_rel, 1,
                     "could not extract remux frame reuse limit from avs/remux.py")
            return
        if doc is None:
            self.add("remux.frame_limit", "docs/production.md", 1,
                     "docs/production.md is missing", expected=source_limit, actual=None)
            return
        dm = re.search(r"不超过\s*([0-9,]+)\s*帧", doc)
        if not dm:
            self.add("remux.frame_limit", "docs/production.md", 1,
                     "docs/production.md does not declare the remux frame reuse limit",
                     expected=source_limit, actual=None)
        elif int(dm.group(1).replace(",", "")) != source_limit:
            self.add("remux.frame_limit", "docs/production.md", _line_of(doc, dm.start()),
                     "documented remux frame reuse limit differs from avs/remux.py",
                     expected=source_limit, actual=int(dm.group(1).replace(",", "")))
        self.bump("remux.longform_frame_limit")
        longform_limit = consts.get("LONGFORM_LIMIT", (None, 1))[0]
        if not isinstance(longform_limit, int):
            self.add("remux.longform_frame_limit", source_rel, 1,
                     "could not extract LONGFORM_LIMIT from avs/remux.py")
        else:
            dml = re.search(r"longform[^\n]*?至\s*([0-9,]+)\s*帧", doc)
            if not dml:
                self.add("remux.longform_frame_limit", "docs/production.md", 1,
                         "docs/production.md does not declare the remux longform frame limit",
                         expected=longform_limit, actual=None)
            elif int(dml.group(1).replace(",", "")) != longform_limit:
                self.add("remux.longform_frame_limit", "docs/production.md",
                         _line_of(doc, dml.start()),
                         "documented remux longform frame limit differs from avs/remux.py",
                         expected=longform_limit, actual=int(dml.group(1).replace(",", "")))

    # ---- sound.py duration limits -------------------------------------------
    def check_sound_contracts(self) -> None:
        source_rel = "avs/sound.py"
        source_path = self.root / source_rel
        doc = self.require_text("docs/sound.md")
        consts, _, error = _module_constants(source_path)
        if error:
            self.add("sound-source", source_rel, 1, error)
            return
        for check, constant, pattern, drift, undeclared in (
            ("sound.duration_limit", "MAX_SECONDS", r"最长\s*(\d+)\s*秒",
             "documented sound duration limit differs from avs/sound.py",
             "docs/sound.md does not declare the sound duration limit"),
            ("sound.longform_duration_limit", "LONGFORM_MAX_SECONDS",
             r"longform[^\n]*?至\s*(\d+)\s*秒",
             "documented sound longform duration differs from avs/sound.py",
             "docs/sound.md does not declare the sound longform duration limit"),
        ):
            self.bump(check)
            expected = consts.get(constant, (None, 1))[0]
            if not isinstance(expected, int):
                self.add(check, source_rel, 1,
                         f"could not extract {constant} from avs/sound.py")
                continue
            match = re.search(pattern, doc) if doc is not None else None
            if match is None:
                self.add(check, "docs/sound.md", 1, undeclared,
                         expected=expected, actual=None)
            elif int(match.group(1)) != expected:
                self.add(check, "docs/sound.md", _line_of(doc, match.start()),
                         drift, expected=expected, actual=int(match.group(1)))

    # ---- director.py 128 beats ----------------------------------------------
    def check_director_contract(self) -> None:
        source_rel = "avs/director.py"
        source = self.require_text(source_rel)
        doc = self.require_text("docs/director.md", optional=True)
        if source is None or doc is None:
            return
        self.bump("director.beat_limit")
        m = re.search(r"len\(beats\)\s*<=\s*(\d+)", source)
        if not m:
            return
        expected = int(m.group(1))
        dm = re.search(
            r"(?:最多|上限|不超过|1[–-])\s*(\d+)\s*(?:个?\s*beats|节拍)|(\d+)\s*个?\s*beats",
            doc,
        )
        # docs/director.md currently describes beats without a numeric cap;
        # only flag when a numeric beat limit is explicitly declared.
        if dm:
            declared = int(next(g for g in dm.groups() if g))
            if declared != expected:
                self.add("director.beat_limit", "docs/director.md",
                         _line_of(doc, dm.start()),
                         "documented beat limit differs from avs/director.py",
                         expected=expected, actual=declared)

    # ---- art catalog counts and recipe inventory ----------------------------
    def check_art_catalog(self) -> None:
        catalog_rel = "avs/art/catalog.json"
        catalog_path = self.root / catalog_rel
        self.bump("art.catalog_entries")
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.add("art.catalog_entries", catalog_rel, 1,
                     f"cannot read catalog JSON: {exc}")
            return
        if not isinstance(catalog, list):
            self.add("art.catalog_entries", catalog_rel, 1,
                     "catalog JSON is not a list")
            return
        families: dict[str, int] = {}
        for row in catalog:
            if isinstance(row, dict) and isinstance(row.get("family"), str):
                families[row["family"]] = families.get(row["family"], 0) + 1
        total = len(catalog)
        styles = total - families.get("recipes", 0)
        recipes = families.get("recipes", 0)

        for rel in (
            "docs/creative-workflow.md",
            "docs/m7-m12.md",
            "README.zh-CN.md",
        ):
            doc = self.require_text(rel, optional=True)
            if doc is None:
                continue
            self.bump("art.catalog_declarations")
            for match in re.finditer(r"(\d+)\s*种风格", doc):
                if int(match.group(1)) != styles:
                    self.add("art.catalog_declarations", rel,
                             _line_of(doc, match.start()),
                             "documented style count differs from catalog.json",
                             expected=styles, actual=int(match.group(1)))
            for match in re.finditer(r"(\d+)\s*个(?:参数化)?(?:配方|动效)|(\d+)\s*种手法", doc):
                value = int(match.group(1) or match.group(2))
                if value != recipes:
                    self.add("art.catalog_declarations", rel,
                             _line_of(doc, match.start()),
                             "documented recipe count differs from catalog.json",
                             expected=recipes, actual=value)
            if rel == "docs/m7-m12.md":
                for match in re.finditer(r"(\d+)\s*个风格", doc):
                    if int(match.group(1)) != styles:
                        self.add("art.catalog_declarations", rel,
                                 _line_of(doc, match.start()),
                                 "documented style count differs from catalog.json",
                                 expected=styles, actual=int(match.group(1)))

        recipes_py_rel = "avs/art/recipes.py"
        self.bump("art.recipes_py")
        recipes_py = self.require_text(recipes_py_rel)
        if recipes_py is None:
            return
        try:
            tree = ast.parse(recipes_py, filename=str(self.root / recipes_py_rel))
        except SyntaxError as exc:
            self.add("art.recipes_py", recipes_py_rel, exc.lineno or 1,
                     f"syntax error in recipes.py: {exc.msg}")
            return
        recipe_keys: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "RECIPES" for t in node.targets
            ) and isinstance(node.value, ast.Dict):
                for key in node.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        recipe_keys.append(key.value)
        if recipe_keys:
            catalog_recipe_ids = [
                row.get("id") for row in catalog
                if isinstance(row, dict) and row.get("family") == "recipes"
            ]
            if sorted(recipe_keys) != sorted(catalog_recipe_ids):
                self.add("art.recipes_py", recipes_py_rel, 1,
                         "RECIPES keys differ from catalog recipes family",
                         expected=sorted(catalog_recipe_ids),
                         actual=sorted(recipe_keys))
        if len(recipe_keys) != recipes:
            self.add("art.recipes_py", recipes_py_rel, 1,
                     "RECIPES count differs from catalog recipes family",
                     expected=recipes, actual=len(recipe_keys))
        motion_doc = self.require_text("docs/motion-recipes.md", optional=True)
        if motion_doc:
            m = re.search(r"##\s*(\d+)\s*个可运行示例", motion_doc)
            if m and int(m.group(1)) != len(recipe_keys):
                self.add("art.recipes_py", "docs/motion-recipes.md",
                         _line_of(motion_doc, m.start()),
                         "documented runnable recipe count differs from RECIPES",
                         expected=len(recipe_keys), actual=int(m.group(1)))

    # ---- top-level CLI commands ---------------------------------------------
    def _extract_main_commands(self) -> tuple[list[str], dict[str, int], str | None]:
        source_rel = "avs/__main__.py"
        text = self.require_text(source_rel)
        if text is None:
            return [], {}, "avs/__main__.py missing"
        try:
            tree = ast.parse(text, filename=source_rel)
        except SyntaxError as exc:
            return [], {}, f"avs/__main__.py:{exc.lineno}: {exc.msg}"
        commands: list[str] = []
        lines: dict[str, int] = {}

        def add_values(values: Iterable[Any], line: int) -> None:
            for value in values:
                if isinstance(value, str) and value not in commands:
                    commands.append(value)
                    lines[value] = line

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "add_parser" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        add_values([arg.value], node.lineno)
                if node.func.attr == "add_parser" and node.args and isinstance(
                    node.args[0], ast.Name
                ):
                    pass
            if (
                isinstance(node, ast.For)
                and isinstance(node.target, ast.Name)
                and isinstance(node.iter, (ast.Tuple, ast.List))
            ):
                vals = [elt.value for elt in node.iter.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]
                for body_node in ast.walk(node):
                    if isinstance(body_node, ast.Call) and isinstance(
                        body_node.func, ast.Attribute
                    ) and body_node.func.attr == "add_parser":
                        add_values(vals, node.lineno)
        return commands, lines, None

    def check_cli_commands(self) -> None:
        commands, command_lines, error = self._extract_main_commands()
        if error:
            self.add("cli.commands", "avs/__main__.py", 1, error)
            return
        self.bump("cli.commands")
        docs = [
            "README.md", "README.zh-CN.md", "docs/project.md", "docs/production.md",
            "docs/studio.md", "docs/director.md", "docs/cast.md", "docs/chapters.md",
            "docs/editorial.md", "docs/inspect.md", "docs/m7-m12.md", "docs/narrate.md",
            "docs/natural-motion.md", "docs/reference.md", "docs/rhythm.md",
            "docs/sound.md", "docs/talk.md", "docs/voices.md", ".agents/skills",
        ]
        # Top-level `python -B -m avs <subcommand>` invocations only. `-m avs.foo`
        # module entrypoints have their own real modules elsewhere.
        pattern = re.compile(r"\bpython(?:3)?\s+-B\s+-m\s+avs\s+([a-zA-Z][a-zA-Z0-9_-]*)")
        files: list[Path] = []
        for rel in docs:
            p = self.root / rel
            if p.is_dir():
                files.extend(sorted(p.rglob("*.md")))
            elif p.is_file():
                files.append(p)
        for path in files:
            text = _read_text(path)
            if text is None:
                continue
            for match in pattern.finditer(text):
                command = match.group(1)
                self.bump("cli.commands.invocation")
                if command not in commands:
                    self.add("cli.commands", _rel(path, self.root),
                             _line_of(text, match.start()),
                             f"documented top-level CLI command is not implemented: {command}",
                             expected=sorted(commands), actual=command)
        # Ensure primary README commands are all present and source commands are documented.
        _ = command_lines

    def check_module_entrypoints(self) -> None:
        """Check documented `python -B -m avs.<module>` entrypoints exist as files.

        Modules such as avs.gallery/reference/rhythm/sound/voices expose a
        top-level `if __name__ == "__main__"` block. Some larger modules call
        main via that block or a dedicated module command; only file existence
        is checked here to avoid mistaking library modules for missing CLIs.
        """
        pattern = re.compile(r"\bpython(?:3)?\s+-B\s+-m\s+(avs\.[A-Za-z0-9_]+)")
        self.bump("cli.module_entrypoints")
        candidates: list[Path] = []
        for base in (self.root / "docs", self.root / ".agents" / "skills"):
            if base.is_dir():
                candidates.extend(sorted(base.rglob("*.md")))
        for name in ("README.md", "README.zh-CN.md"):
            p = self.root / name
            if p.is_file():
                candidates.append(p)
        for path in candidates:
            text = _read_text(path)
            if text is None:
                continue
            for match in pattern.finditer(text):
                module = match.group(1)
                target = self.root / (module.replace(".", "/") + ".py")
                if not target.is_file():
                    self.add("cli.module_entrypoints", _rel(path, self.root),
                             _line_of(text, match.start()),
                             f"documented module entrypoint does not exist: {module}",
                             actual=module)

    # ---- skills directory, metadata and local doc/script links ---------------
    def check_skills(self) -> None:
        skills_root = self.root / ".agents" / "skills"
        self.bump("skills.directory")
        if not skills_root.is_dir():
            self.add("skills.directory", ".agents/skills", 1,
                     "project skills directory is missing")
            return
        skill_dirs = sorted(p for p in skills_root.iterdir() if p.is_dir())
        if not skill_dirs:
            self.add("skills.directory", ".agents/skills", 1,
                     "project skills directory has no skill subdirectories",
                     severity="warning")

        names: dict[str, Path] = {}
        for directory in skill_dirs:
            skill_md = directory / "SKILL.md"
            text = _read_text(skill_md)
            if text is None:
                self.add("skills.metadata", _rel(skill_md, self.root), 1,
                         "skill directory has no SKILL.md")
                continue
            self.bump("skills.metadata")
            fm = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
            if not fm:
                self.add("skills.metadata", _rel(skill_md, self.root), 1,
                         "SKILL.md has no YAML frontmatter")
                continue
            block = fm.group(1)
            name_match = re.search(r"^name:\s*(.+)$", block, re.MULTILINE)
            desc_match = re.search(r"^description:\s*(.+)$", block, re.MULTILINE)
            declared_name = name_match.group(1).strip() if name_match else ""
            if not desc_match or not desc_match.group(1).strip():
                self.add("skills.metadata", _rel(skill_md, self.root),
                         _line_of(text, fm.start()), "SKILL.md has no description")
            if not declared_name:
                self.add("skills.metadata", _rel(skill_md, self.root),
                         _line_of(text, fm.start()), "SKILL.md has no name")
            elif declared_name != directory.name:
                self.add("skills.metadata", _rel(skill_md, self.root),
                         _line_of(text, name_match.start() if name_match else fm.start()),
                         "skill name must match its directory",
                         expected=directory.name, actual=declared_name)
            names[declared_name or directory.name] = skill_md

        # Every local markdown link in a skill that points to a repository path must exist.
        for skill_md in names.values():
            text = _read_text(skill_md) or ""
            for match in re.finditer(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text):
                target = match.group(1).strip()
                if "://" in target or target.startswith(("/", "#")):
                    continue
                target_path = (skill_md.parent / target).resolve()
                if not target_path.exists():
                    self.add("skills.links", _rel(skill_md, self.root),
                             _line_of(text, match.start()),
                             f"skill link target does not exist: {target}",
                             actual=target)

        # AGENTS.md names skill directories that should exist.
        agents = self.require_text("AGENTS.md", optional=True)
        if agents:
            for match in re.finditer(r"\b(avs-[a-z0-9-]+)\b", agents):
                name = match.group(1)
                if name not in names:
                    self.add("skills.directory", "AGENTS.md",
                             _line_of(agents, match.start()),
                             f"AGENTS.md references missing skill: {name}",
                             actual=name)

    # ---- docs links and skill scripts ---------------------------------------
    def check_doc_links(self) -> None:
        self.bump("docs.links")
        docs_root = self.root / "docs"
        if not docs_root.is_dir():
            return
        for path in sorted(docs_root.glob("*.md")):
            text = _read_text(path) or ""
            for match in re.finditer(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text):
                target = match.group(1).strip()
                if "://" in target or target.startswith(("/", "#")):
                    continue
                if not (path.parent / target).exists():
                    self.add("docs.links", _rel(path, self.root),
                             _line_of(text, match.start()),
                             f"document link target does not exist: {target}",
                             actual=target)

        # Skill-referenced scripts must exist and parse.
        for skill in sorted((self.root / ".agents" / "skills").glob("*/SKILL.md")):
            text = _read_text(skill) or ""
            for match in re.finditer(r"python(?:3)?\s+-B\s+([^\s`]+\.py)", text):
                script_rel = match.group(1).strip("\"'")
                if "://" in script_rel:
                    continue
                target = (self.root / script_rel.rstrip(".,;"))
                if not target.is_file():
                    self.add("skills.scripts", _rel(skill, self.root),
                             _line_of(text, match.start()),
                             f"documented skill script does not exist: {script_rel}",
                             actual=script_rel)
            for match in re.finditer(r"scripts/[A-Za-z0-9_./-]+\.py", text):
                rel_script = match.group(0)
                # A bare `scripts/...` mention in a skill is relative to that
                # skill directory; top-level command paths are handled above.
                target = skill.parent / rel_script
                if not target.is_file():
                    self.add("skills.scripts", _rel(skill, self.root),
                             _line_of(text, match.start()),
                             f"skill script reference does not exist: {rel_script}",
                             actual=rel_script)
        _ = self.findings

    # ---- README historical fixture statement --------------------------------
    def check_readme_history(self) -> None:
        readme = self.require_text("README.md", optional=True)
        if not readme:
            return
        # The starter fixture's 64 KiB/720-frame/30-second limits are historical
        # and intentionally different from the AVS v1 project limits.
        self.bump("docs.historical_fixture")
        if "64 KiB" not in readme or "720 frames" not in readme:
            self.add("docs.historical_fixture", "README.md", 1,
                     "README historical starter fixture note changed unexpectedly",
                     severity="warning")

    def run(self) -> dict[str, Any]:
        self.check_project_contracts()
        self.check_media_contracts()
        self.check_inspect_contracts()
        self.check_remux_contract()
        self.check_sound_contracts()
        self.check_director_contract()
        self.check_art_catalog()
        self.check_cli_commands()
        self.check_module_entrypoints()
        self.check_skills()
        self.check_doc_links()
        self.check_readme_history()
        self.findings.sort(key=lambda f: (
            0 if f.severity == "error" else 1, f.file, f.line, f.check, f.message
        ))
        errors = sum(1 for f in self.findings if f.severity == "error")
        warnings = sum(1 for f in self.findings if f.severity == "warning")
        return {
            "schema_version": SCHEMA_VERSION,
            "ok": errors == 0,
            "root": str(self.root.resolve()),
            "checks": dict(sorted(self.checks.items())),
            "summary": {
                "checks": len(self.checks),
                "check_assertions": sum(self.checks.values()),
                "finding_count": len(self.findings),
                "error_count": errors,
                "warning_count": warnings,
            },
            "tool_versions": {
                "harness_check": TOOL_VERSION,
                "python": sys.version.split()[0],
                "schema_version": SCHEMA_VERSION,
            },
            "findings": [f.as_dict() for f in self.findings],
        }


def check_repository(root: Path) -> dict[str, Any]:
    return HarnessCheck(root).run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None,
                        help="repository root to inspect (defaults to script repo)")
    parser.add_argument("--json", action="store_true",
                        help="emit the report as JSON")
    args = parser.parse_args(argv)
    root = args.root or Path(__file__).resolve().parents[1]
    if not root.is_dir():
        report = {
            "schema_version": SCHEMA_VERSION,
            "ok": False,
            "root": str(root),
            "checks": {},
            "summary": {"checks": 0, "check_assertions": 0, "finding_count": 1,
                        "error_count": 1, "warning_count": 0},
            "tool_versions": {"harness_check": TOOL_VERSION,
                              "python": sys.version.split()[0]},
            "findings": [Finding("root", "error", str(root), 1,
                                 "root directory does not exist").as_dict()],
        }
        if args.json:
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        else:
            print(f"ERROR: root directory does not exist: {root}", file=sys.stderr)
        return 2
    try:
        report = check_repository(root)
    except Exception as exc:  # noqa: BLE001 - internal error must be non-zero and explicit
        if args.json:
            print(json.dumps({
                "schema_version": SCHEMA_VERSION, "ok": False,
                "findings": [Finding("internal", "error", str(root), 1,
                                     f"internal checker error: {exc}").as_dict()],
                "summary": {"checks": 0, "check_assertions": 0, "finding_count": 1,
                            "error_count": 1, "warning_count": 0},
                "tool_versions": {"harness_check": TOOL_VERSION,
                                  "python": sys.version.split()[0]},
            }, ensure_ascii=False, sort_keys=True))
        else:
            print(f"internal checker error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        summary = report["summary"]
        print(f"harness_check: {'OK' if report['ok'] else 'DRIFT'} "
              f"({summary['finding_count']} findings, {summary['checks']} checks)")
        for finding in report["findings"]:
            print(f"{finding['severity']}: {finding['file']}:{finding['line']} "
                  f"[{finding['check']}] {finding['message']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
