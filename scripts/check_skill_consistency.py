#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""News-Editor Skill 自一致性检查。

防止规范漂移：被取代的术语/坐标残留、失效的内部链接、缺失资产、脚本语法错误。
pre-commit 通过 hooks/pre-commit 调用；FAIL 退出码 1，WARN 退出码 0。
"""

from __future__ import annotations

import re
import math
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "SKILL.md", *sorted((ROOT / "references").glob("*.md"))]
SCRIPTS_DIR = ROOT / "scripts"

# CHANGELOG 记录历史，允许提及旧术语
CURRENT_DOCS = [p for p in DOCS if p.name != "CHANGELOG.md"]

# (模式, 级别, 说明)；对个别已正确降级的历史兼容代码豁免
BANNED_PATTERNS = [
    (re.compile(r"(outputs[/\\]|`outputs`|<项目根>/outputs)"), "FAIL", "输出区已迁移（根目录见 config.json），残留 outputs 引用"),
    (re.compile(r"edge[-_]tts|Edge TTS", re.IGNORECASE), "FAIL", "Edge TTS 已弃用；新制作环境不得包含（CHANGELOG 除外）"),
    (re.compile(r"layout-lock-v[12](\.json)?"), "WARN", "V1/V2 锁定坐标仅历史参考，现行唯一坐标源是 layout-lock-v3.json"),
    (re.compile(r"1080[×x]464|1080[×x]1054|1080[×x]402"), "WARN", "V1 分板数字（464/1054/402）残留"),
    (re.compile(r"D:.每日新闻"), "FAIL", "输出根目录是 FACT，只允许存在于 config.json；文档请引用 config 的 output.root"),
    (re.compile(r"x=\d+,\s*y=\d+"), "WARN", "坐标复述：FACT 只允许存在于 config.json 与锁定 JSON；人读镜像仅限 locked-layout-validation.md"),
    (re.compile(r"Chinese \(Mandarin\)_"), "WARN", "音色 ID 复述：默认值只存在于 config.json；API 说明文档 minimax-tts.md 除外"),
    (re.compile(r"render_locked_news|mix_news_audio|smoke_test_mixed_renderer"), "WARN", "脚本已由 render_news_brief.py / mix_timeline_audio.py / smoke_test_brief_pipeline.py 取代"),
    (re.compile(r"片头就必须有免责小字|没有素材但信息.*用纯图文形态|总时长在 config 的快讯区间内"), "FAIL", "旧版资料说明、无素材回退或时长约束"),
]
EXEMPT_FILES = {  # 相对 ROOT 的文件 → 豁免的 (模式序号) 集合
    "scripts/check_environment.ps1": {1},  # edge-tts 已降级为 legacy 非必需检查，保留兼容
    "scripts/check_skill_consistency.py": {0, 2, 4, 5, 6, 7, 8},  # 检查器自身的模式定义字符串
    "scripts/minimax_tts.py": {6},  # config 缺失时的内置兜底音色（防御性编程）
}
# FACT 复述的合法位置（模式序号 → 允许出现的文件集合，均为相对 ROOT 路径）
FACT_EXEMPT_DOCS = {
    4: {"config.json", "CHANGELOG.md"},                       # 输出根路径
    5: {"config.json", "CHANGELOG.md", "references/locked-layout-validation.md"},  # 坐标（人读镜像）
    6: {"config.json", "CHANGELOG.md", "references/minimax-tts.md"},               # 音色 ID（API 文档）
}

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
ASSET_RE = re.compile(r"(assets/[\w\-./]+\.\w+)")


def check_terms(issues: list) -> None:
    # "不得使用/已弃用 Edge TTS" 等政策声明是合法表述，不构成残留
    policy_words = ("不得", "不再", "已弃用", "弃用", "禁止", "迁移", "历史", "兼容", "仅供")
    targets = [*(p.resolve() for p in CURRENT_DOCS), ROOT / "README.md", *sorted(SCRIPTS_DIR.glob("*.ps1")),
               *sorted(SCRIPTS_DIR.glob("*.py")), ROOT / "config.json"]
    targets = [p for p in targets if p.exists()]
    for path in targets:
        rel = path.relative_to(ROOT).as_posix()
        exempt = EXEMPT_FILES.get(rel, set())
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for idx, (pattern, level, message) in enumerate(BANNED_PATTERNS):
            if idx in exempt or rel in FACT_EXEMPT_DOCS.get(idx, set()):
                continue
            for m in pattern.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                line_text = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
                if idx == 1 and any(w in line_text for w in policy_words):
                    continue
                issues.append((level, f"{rel}:{line_no}", f"{message}（命中: {m.group(0)[:40]}）"))


def check_config(issues: list) -> None:
    import json
    path = ROOT / "config.json"
    if not path.exists():
        issues.append(("FAIL", "config.json", "缺失唯一 FACT 事实源 config.json"))
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        issues.append(("FAIL", "config.json", f"JSON 解析失败: {error}"))
        return
    for section in ("skill_update", "orchestration", "editorial_feedback", "output", "platform_publish", "workspace",
                    "topic_screening", "audio", "voice", "mix", "video", "layout", "cover", "bgm_library"):
        if section not in data:
            issues.append(("FAIL", "config.json", f"缺少必需段: {section}"))
    version_path = ROOT / "VERSION"
    if not version_path.exists():
        issues.append(("FAIL", "VERSION", "缺失版本文件"))
    else:
        version_text = version_path.read_text(encoding="utf-8").strip()
        if version_text != str(data.get("version", "")):
            issues.append(("FAIL", "VERSION", "VERSION 与 config.json version 不一致"))
        readme = ROOT / "README.md"
        badge = re.search(r"img\.shields\.io/badge/version-([0-9]+\.[0-9]+\.[0-9]+)-", readme.read_text(encoding="utf-8")) if readme.exists() else None
        if not badge or badge.group(1) != version_text:
            issues.append(("FAIL", "README.md", "首页版本徽章必须与 VERSION 一致"))
        changelog = ROOT / "CHANGELOG.md"
        if changelog.exists():
            match = re.search(r"^##\s+([^\s]+)", changelog.read_text(encoding="utf-8"), re.MULTILINE)
            if not match or match.group(1) != version_text:
                issues.append(("FAIL", "CHANGELOG.md", "首个版本标题必须与 VERSION 一致"))

    update = data.get("skill_update", {})
    expected_update = {
        "repository": "https://github.com/15972706120-coder/news-editor-skill.git",
        "remote": "origin",
        "branch": "main",
        "policy": "strict_before_every_run",
        "allow_stale_on_failure": False,
    }
    for key, expected in expected_update.items():
        if update.get(key) != expected:
            issues.append(("FAIL", "config.json", f"skill_update.{key} 必须为 {expected!r}"))
    for key in ("network_timeout_seconds", "network_attempts"):
        if not isinstance(update.get(key), int) or update[key] <= 0:
            issues.append(("FAIL", "config.json", f"skill_update.{key} 必须是正整数"))

    orchestration = data.get("orchestration", {})
    expected_orchestration = {
        "enabled": True,
        "remote_gate_owner": "orchestrator",
        "child_gate_mode": "pinned_local_sha",
        "run_manifest_schema": "news-editor-orchestrated-run/v1",
        "task_packet_schema": "news-editor-task-packet/v1",
        "handoff_schema": "news-editor-handoff/v1",
    }
    for key, expected in expected_orchestration.items():
        if orchestration.get(key) != expected:
            issues.append(("FAIL", "config.json", f"orchestration.{key} 必须为 {expected!r}"))
    feedback = data.get("editorial_feedback", {})
    for key, expected in {"package_schema":"news-editor-editorial/v1", "report_schema":"news-editor-editorial-report/v1", "requested_count_policy":"target_with_verified_delivery"}.items():
        if feedback.get(key) != expected:
            issues.append(("FAIL", "config.json", f"editorial_feedback.{key} 必须为 {expected!r}"))
    if type(feedback.get("max_in_progress_topics")) is not int or feedback["max_in_progress_topics"] < 1:
        issues.append(("FAIL", "config.json", "editorial_feedback.max_in_progress_topics 必须是正整数"))
    windows = feedback.get("observation_windows_hours")
    if not isinstance(windows,list) or not windows or any(type(v) is not int or v <= 0 for v in windows) or windows != sorted(set(windows)):
        issues.append(("FAIL", "config.json", "观察窗口必须为递增且唯一的正整数小时列表"))
    for name in ("editorial_contract", "editorial_ledger", "performance_review"):
        for filename in (f"{name}.py",f"test_{name}.py"):
            if not (SCRIPTS_DIR/filename).is_file():
                issues.append(("FAIL",f"scripts/{filename}","缺失编辑反馈执行/回归文件"))
    if not (ROOT/"references/editorial-feedback-loop.md").is_file():
        issues.append(("FAIL","references/editorial-feedback-loop.md","缺失编辑与数据反馈规范"))
    max_age = orchestration.get("run_manifest_max_age_hours")
    workers = orchestration.get("max_parallel_workers")
    decisions = orchestration.get("max_handoff_decisions")
    if not isinstance(max_age, int) or not 1 <= max_age <= 24:
        issues.append(("FAIL", "config.json", "orchestration.run_manifest_max_age_hours 必须为 1–24 小时"))
    if not isinstance(workers, int) or not 1 <= workers <= 8:
        issues.append(("FAIL", "config.json", "orchestration.max_parallel_workers 必须为 1–8"))
    if not isinstance(decisions, int) or not 1 <= decisions <= 8:
        issues.append(("FAIL", "config.json", "orchestration.max_handoff_decisions 必须为 1–8"))
    expected_roles = {
        "facts", "copy_pacing", "video_scout", "cover_scout",
        "timeline_editor", "audio", "render", "qa",
    }
    role_roots = orchestration.get("role_output_roots")
    if not isinstance(role_roots, dict) or set(role_roots) != expected_roles:
        issues.append(("FAIL", "config.json", "orchestration.role_output_roots 必须完整定义八个固定角色"))
    elif len(set(role_roots.values())) != len(role_roots) or any(
            not isinstance(value, str) or not value or value.startswith(("/", "\\")) or ".." in value
            for value in role_roots.values()):
        issues.append(("FAIL", "config.json", "各角色输出根必须是唯一、非空、无路径穿越的相对路径"))

    gate_script = ROOT / "scripts/ensure_latest_skill.ps1"
    if not gate_script.exists():
        issues.append(("FAIL", "scripts/ensure_latest_skill.ps1", "缺失 GitHub 最新版本启动门脚本"))
    skill_path = ROOT / "SKILL.md"
    if skill_path.exists():
        skill_text = skill_path.read_text(encoding="utf-8")
        gate_pos = skill_text.find("ensure_latest_skill.ps1")
        config_pos = skill_text.find("## 当前默认配置")
        if gate_pos < 0 or config_pos < 0 or gate_pos > config_pos:
            issues.append(("FAIL", "SKILL.md", "版本启动门必须位于当前配置和所有任务动作之前"))
        for required_phrase in ("CHILD_CONTEXT_READY", "subagent-orchestration.md", "orchestration_contract.py",
                                "build_brief.py", "inventory", "LOCAL_DELIVERED", "publish_news_output.ps1"):
            if required_phrase not in skill_text:
                issues.append(("FAIL", "SKILL.md", f"缺少流程入口: {required_phrase}"))
    required_orchestration_files = (
        ROOT / "references/subagent-orchestration.md",
        ROOT / "scripts/orchestration_contract.py",
        ROOT / "scripts/test_orchestration_contract.py",
    )
    for required_path in required_orchestration_files:
        if not required_path.is_file():
            issues.append(("FAIL", required_path.relative_to(ROOT).as_posix(), "缺失子智能体编排契约文件"))
    if gate_script.exists():
        gate_text = gate_script.read_text(encoding="utf-8")
        for required_phrase in ("ParentRunManifest", "ParentRunManifestSha256", "CHILD_CONTEXT_READY"):
            if required_phrase not in gate_text:
                issues.append(("FAIL", "scripts/ensure_latest_skill.ps1", f"缺少子版本证明字段: {required_phrase}"))
    if not str(data.get("output", {}).get("root", "")):
        issues.append(("FAIL", "config.json", "output.root 为空"))
    ratio = data.get("video", {}).get("footage", {}).get("max_subtitle_blur_ratio")
    if type(ratio) not in (int, float) or not 0 < ratio <= 0.2:
        issues.append(("FAIL", "config.json", "字幕模糊面积上限须大于零且不高于用户要求的 20%"))
    lock = data.get("layout", {}).get("active_lock_file", "")
    if lock and not (ROOT / lock).exists():
        issues.append(("FAIL", "config.json", f"layout.active_lock_file 指向的文件不存在: {lock}"))
    bgm = data.get("mix", {}).get("bgm_source", "")
    if bgm and not (ROOT / bgm).exists():
        issues.append(("FAIL", "config.json", f"mix.bgm_source 指向的文件不存在: {bgm}"))

    quality = data.get("cover", {}).get("quality", {})
    quality_keys = ("preferred_max_upscale_ratio", "hard_max_upscale_ratio", "scale_ratio_tolerance")
    valid_quality = all(
        type(quality.get(key)) in (int, float) and math.isfinite(quality[key]) and quality[key] > 0
        for key in quality_keys
    )
    if not valid_quality:
        issues.append(("FAIL", "config.json", "cover.quality 的三个几何阈值必须是有限正数"))
    elif (quality["preferred_max_upscale_ratio"] > quality["hard_max_upscale_ratio"]
          or quality["scale_ratio_tolerance"] >= 1):
        issues.append(("FAIL", "config.json", "cover.quality 首选值不得超过硬上限，比例容差必须小于 1"))
    for filename in ("check_cover_geometry.py", "test_cover_geometry.py"):
        if not (SCRIPTS_DIR / filename).is_file():
            issues.append(("FAIL", f"scripts/{filename}", "缺失封面几何门或其回归测试"))

    editorial = data.get("cover", {}).get("editorial_selection", {})
    candidate_range = editorial.get("candidate_count_range")
    score_scale = editorial.get("score_scale")
    dimensions = editorial.get("dimensions")
    tie_break = editorial.get("tie_break_order")
    minimum_each = editorial.get("minimum_each_dimension")
    minimum_total = editorial.get("minimum_total_score")
    expected_dimensions = [
        "technical_clarity", "subject_legibility", "topic_relevance", "visual_impact",
    ]
    if not (isinstance(candidate_range, list) and len(candidate_range) == 2
            and all(type(v) is int for v in candidate_range)
            and 2 <= candidate_range[0] <= candidate_range[1] <= 8):
        issues.append(("FAIL", "config.json", "cover.editorial_selection.candidate_count_range 必须是 2–8 内的递增整数范围"))
    if not (isinstance(score_scale, list) and len(score_scale) == 2
            and all(type(v) is int for v in score_scale) and score_scale[0] < score_scale[1]):
        issues.append(("FAIL", "config.json", "cover.editorial_selection.score_scale 必须是递增整数范围"))
    if dimensions != expected_dimensions:
        issues.append(("FAIL", "config.json", "cover.editorial_selection.dimensions 必须完整定义四项封面人工门"))
    if not isinstance(tie_break, list) or set(tie_break) != set(expected_dimensions) or len(tie_break) != 4:
        issues.append(("FAIL", "config.json", "cover.editorial_selection.tie_break_order 必须是四项人工门的完整排列"))
    if isinstance(score_scale, list) and len(score_scale) == 2 and all(type(v) is int for v in score_scale):
        if not (type(minimum_each) is int and score_scale[0] <= minimum_each <= score_scale[1]):
            issues.append(("FAIL", "config.json", "cover.editorial_selection.minimum_each_dimension 超出评分范围"))
        dimension_count = len(expected_dimensions)
        if not (type(minimum_each) is int and type(minimum_total) is int
                and minimum_each * dimension_count <= minimum_total <= score_scale[1] * dimension_count):
            issues.append(("FAIL", "config.json", "cover.editorial_selection.minimum_total_score 与单项门槛或总分上限冲突"))

    video = data.get("video", {})
    profiles = video.get("duration_profiles", {})
    brief = profiles.get("brief_seconds_range")
    hard_max = profiles.get("hard_max_seconds")
    if not (isinstance(brief, list) and len(brief) == 2
            and all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in brief) and brief[0] < brief[1]):
        issues.append(("FAIL", "config.json", "video.duration_profiles.brief_seconds_range 必须是递增的正数范围"))
    if not (type(hard_max) in (int, float) and math.isfinite(hard_max)
            and isinstance(brief, list) and len(brief) == 2 and brief[1] <= hard_max):
        issues.append(("FAIL", "config.json", "video.duration_profiles.hard_max_seconds 不得小于快讯档上限"))
    timing = video.get("timing", {})
    for key in ("first_caption_delay_seconds", "reading_base_seconds", "reading_per_unit_seconds", "min_block_seconds",
                "first_voice_lead_seconds", "voice_gap_seconds", "tail_hold_seconds", "text_line_reveal_seconds",
                "text_final_hold_seconds"):
        value = timing.get(key)
        if not (type(value) in (int, float) and math.isfinite(value) and value >= 0):
            issues.append(("FAIL", "config.json", f"video.timing.{key} 必须是非负有限数"))
    limits = video.get("copy_limits", {})
    for key in ("headline_line_units", "result_line_units", "caption_line_units", "publish_title_units"):
        value = limits.get(key)
        if not (type(value) in (int, float) and math.isfinite(value) and value > 0):
            issues.append(("FAIL", "config.json", f"video.copy_limits.{key} 必须是有限正数"))
    blocks = limits.get("caption_blocks_range")
    if not (isinstance(blocks, list) and len(blocks) == 2 and all(type(v) is int for v in blocks) and blocks[0] < blocks[1]):
        issues.append(("FAIL", "config.json", "video.copy_limits.caption_blocks_range 必须是递增整数范围"))
    footage = video.get("footage", {})
    if not (type(footage.get("max_clips")) is int and footage["max_clips"] >= 1
            and footage.get("transition") == "cut"):
        issues.append(("FAIL", "config.json", "video.footage 必须定义镜头数上限并固定为硬切"))
    overlays = video.get("overlays", {})
    if not (type(overlays.get("max_count")) is int and overlays["max_count"] >= 0):
        issues.append(("FAIL", "config.json", "video.overlays.max_count 必须是非负整数"))

    audio = data.get("audio", {})
    modes = audio.get("modes", {})
    if audio.get("default_mode") not in modes or set(modes) != {"bgm_only", "original_bgm", "tts_bgm"}:
        issues.append(("FAIL", "config.json", "audio.default_mode 必须是三种已定义音频模式之一"))
    targets = data.get("mix", {}).get("loudness_targets", {})
    for mode in ("bgm_only", "original_bgm", "tts_bgm"):
        target = targets.get(mode, {})
        window = target.get("integrated_lufs_range")
        peak = target.get("max_true_peak_dbtp")
        if not (isinstance(window, list) and len(window) == 2
                and all(type(v) in (int, float) and math.isfinite(v) for v in window) and window[0] < window[1]
                and type(peak) in (int, float) and math.isfinite(peak)):
            issues.append(("FAIL", "config.json", f"mix.loudness_targets.{mode} 必须定义响度区间与真峰值上限"))
    screening = data.get("topic_screening", {})
    if set(screening.get("grades", {})) != {"S", "A", "B"}:
        issues.append(("FAIL", "config.json", "topic_screening.grades 必须完整定义 S/A/B 三级"))
    beats = screening.get("beat_priority", [])
    labels = screening.get("beat_labels", {})
    if not beats or len(set(beats)) != len(beats) or set(beats) != set(labels):
        issues.append(("FAIL", "config.json", "topic_screening.beat_priority 必须唯一且与 beat_labels 一一对应"))
    cover_policy = data.get("cover", {}).get("source_policy", {})
    if cover_policy.get("allowed") != ["image", "video_frame"]:
        issues.append(("FAIL", "config.json", "cover.source_policy.allowed 必须恰为 image 与 video_frame"))
    still = video.get("still_media", {})
    ratio = still.get("max_body_ratio")
    max_segments = still.get("max_segments")
    zoom_delta = still.get("min_motion_zoom_delta")
    max_zoom = still.get("max_motion_zoom")
    max_shift = still.get("max_anchor_shift")
    if not (type(ratio) in (int, float) and 0 < ratio < 0.5):
        issues.append(("FAIL", "config.json", "正文静态素材占比必须大于 0 且低于 50%"))
    if not (type(max_segments) is int and 0 < max_segments <= 2):
        issues.append(("FAIL", "config.json", "正文静态素材段数上限必须为 1–2"))
    if not (type(zoom_delta) in (int, float) and 0 < zoom_delta < 0.2
            and type(max_zoom) in (int, float) and 1 + zoom_delta <= max_zoom <= 1.2
            and type(max_shift) in (int, float) and 0 <= max_shift <= 0.1):
        issues.append(("FAIL", "config.json", "静态素材关键帧缩放或锚点范围无效"))


def check_cover_policy(issues: list) -> None:
    # 定向拦截曾导致 Agent 误用的活动条款，不拦截正文底部字幕例外。
    stale_phrases = (
        "局部区域允许精确模糊",
        "只对实际残留的原始文字框做精确局部模糊",
        "精确局部模糊最后",
        "只有确实残留的原始文字框允许精确局部模糊",
        "只有仍残留的原文字区域才允许精确局部模糊",
        "封面和正文都先尝试换帧、裁切和焦点位移；只允许模糊",
        "封面使用原生无缩放抽帧",
        "底图必须从下载原片原生无缩放抽帧",
        "封面底图必须是清晰、对焦准确、主体可辨的真实下载帧",
        "封面候选帧",
        "封面适用性和最终决定",
    )
    for path in CURRENT_DOCS:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(phrase in line for phrase in stale_phrases):
                issues.append(("FAIL", f"{path.relative_to(ROOT).as_posix()}:{number}",
                               "封面零模糊规则冲突；正文字幕例外不得用于封面"))


def check_links(issues: list) -> None:
    for path in CURRENT_DOCS + [ROOT/"README.md"]:
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in LINK_RE.finditer(text):
            target = m.group(1)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                issues.append(("FAIL", f"{rel}", f"内部链接目标不存在: {target}"))


def check_assets(issues: list) -> None:
    for path in CURRENT_DOCS + [ROOT / "README.md"]:
        if not path.exists():
            continue
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in ASSET_RE.finditer(text):
            if not (ROOT / m.group(1)).exists():
                issues.append(("FAIL", f"{rel}", f"引用的资产不存在: {m.group(1)}"))


def check_python_syntax(issues: list) -> None:
    for path in sorted(SCRIPTS_DIR.glob("*.py")):
        result = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            issues.append(("FAIL", path.relative_to(ROOT).as_posix(),
                           f"Python 语法错误: {result.stderr.strip().splitlines()[-1] if result.stderr else 'unknown'}"))


def check_active_layout(issues: list) -> None:
    import json
    active = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["layout"]["active_lock_file"]
    path = ROOT / active
    if not path.is_file():
        issues.append(("FAIL", "config.json", f"layout.active_lock_file 指向的文件不存在: {active}"))
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("status") != "active" or data.get("version") != "3.0":
        issues.append(("FAIL", active, "活动锁定版式必须是 status=active 的 3.0 版"))
    zones = data.get("body", {})
    for key in ("headline_block", "result_line", "disclaimer", "footage", "caption", "source_safe_bbox"):
        if key not in zones:
            issues.append(("FAIL", active, f"缺少正文版式分区 body.{key}"))
    for key in ("headline", "panel", "text", "caption", "background"):
        if key not in data.get("brief_text", {}):
            issues.append(("FAIL", active, f"缺少纯图文版式分区 brief_text.{key}"))
    previous = ROOT / "assets/references/locked-layout" / str(data.get("supersedes"))
    if not previous.is_file():
        issues.append(("FAIL", active, "被取代的上一版锁定文件必须保留供回看旧成片"))


def main() -> int:
    issues: list[tuple[str, str, str]] = []
    check_config(issues)
    check_cover_policy(issues)
    check_terms(issues)
    check_links(issues)
    check_assets(issues)
    check_python_syntax(issues)
    check_active_layout(issues)

    fails = [i for i in issues if i[0] == "FAIL"]
    warns = [i for i in issues if i[0] == "WARN"]
    for level, where, message in sorted(issues):
        print(f"[{level}] {where} — {message}")
    print(f"\n检查完成: {len(fails)} FAIL / {len(warns)} WARN")
    if fails:
        print("存在 FAIL，提交被阻止；修复后再提交。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
