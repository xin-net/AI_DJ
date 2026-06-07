from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, UTC
from pathlib import Path
from typing import Any


DEFAULT_STYLE = """# 音乐风格画像

## 核心风格关键词
温暖陪伴 / 情绪友好 / 旋律优先

## 情感状态（近期）
偏好放松、可呼吸、不极端的情绪曲线

## 历史需求模式
- 宣泄型：20%
- 处方型：50%
- 陪伴型：30%

## 曲风分布（历史）
- 华语抒情：45%
- 经典流行：35%
- 轻柔民谣/氛围：20%

## 最爱歌手 Top 10
- 暂无稳定统计

## 最爱歌曲 Top 10
- 暂无稳定统计

## 特殊偏好备注
- 偏好低刺激、可呼吸、不极端的情绪曲线

## 近期确认偏好
"""

REQUIRED_SECTIONS = {
    "核心风格关键词": "温暖陪伴 / 情绪友好 / 旋律优先",
    "情感状态（近期）": "偏好放松、可呼吸、不极端的情绪曲线",
    "历史需求模式": "- 宣泄型：20%\n- 处方型：50%\n- 陪伴型：30%",
    "曲风分布（历史）": "- 华语抒情：45%\n- 经典流行：35%\n- 轻柔民谣/氛围：20%",
    "最爱歌手 Top 10": "- 暂无稳定统计",
    "最爱歌曲 Top 10": "- 暂无稳定统计",
    "特殊偏好备注": "- 偏好低刺激、可呼吸、不极端的情绪曲线",
    "近期确认偏好": "",
}


def _split_items(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[/、,，|]", value) if item.strip()]


class MusicStyleService:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(DEFAULT_STYLE, encoding="utf-8")
        self.ensure_complete()

    def read(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def update(self, content: str) -> None:
        self.path.write_text(self.normalize(content), encoding="utf-8")

    def ensure_complete(self) -> None:
        normalized = self.normalize(self.read())
        if normalized != self.read():
            self.path.write_text(normalized, encoding="utf-8")

    def normalize(self, content: str) -> str:
        text = self._strip_markdown_fence(content).strip()
        if not text.startswith("# 音乐风格画像"):
            text = "# 音乐风格画像\n\n" + text.lstrip("#").strip()
        sections = self._sections(text)
        rebuilt = ["# 音乐风格画像"]
        for section, default_body in REQUIRED_SECTIONS.items():
            body_lines = sections.get(section, [])
            body = "\n".join(line.rstrip() for line in body_lines).strip() or default_body
            rebuilt.append(f"## {section}\n{body}".rstrip())
        known = set(REQUIRED_SECTIONS)
        for section, body_lines in sections.items():
            if section in known:
                continue
            body = "\n".join(line.rstrip() for line in body_lines).strip()
            rebuilt.append(f"## {section}\n{body}".rstrip())
        return "\n\n".join(rebuilt).rstrip() + "\n"

    def profile(self) -> dict[str, object]:
        content = self.read()
        sections = self._sections(content)
        return {
            "keywords": self._keywords(sections),
            "recent_emotion": self._first_text(sections.get("情感状态（近期）", [])),
            "demand_modes": self._demand_modes(sections.get("历史需求模式", [])),
            "genre_distribution": self._percent_rows(sections.get("曲风分布（历史）", [])),
            "top_artists": self._ranked_items(sections.get("最爱歌手 Top 10", [])),
            "top_songs": self._ranked_items(sections.get("最爱歌曲 Top 10", [])),
            "special_preferences": self._bullets(sections.get("特殊偏好备注", [])),
            "confirmed_preferences": self._bullets(sections.get("近期确认偏好", []))[-5:],
            "updated_at": datetime.fromtimestamp(self.path.stat().st_mtime, UTC).isoformat(),
        }

    def record_song_play(self, session_summary: dict[str, Any], song: dict[str, Any]) -> None:
        title = str(song.get("title", "")).strip()
        artist = str(song.get("artist", "")).strip()
        if not title or not artist:
            return

        content = self.read()
        sections = self._sections(content)
        sections["最爱歌手 Top 10"] = self._increment_ranked_counter(
            sections.get("最爱歌手 Top 10", []),
            artist,
        )
        sections["最爱歌曲 Top 10"] = self._increment_ranked_counter(
            sections.get("最爱歌曲 Top 10", []),
            f"《{title}》{artist}",
        )
        demand_mode = self._infer_demand_mode(session_summary)
        sections["历史需求模式"] = self._smooth_demand_modes(
            sections.get("历史需求模式", []),
            demand_mode,
        )
        recent = self._recent_emotion_text(session_summary)
        if recent:
            sections["情感状态（近期）"] = [recent]
        self.update(self._build_from_sections(sections))

    def record_session_summary(self, session_summary: dict[str, Any]) -> None:
        sections = self._sections(self.read())
        recent = self._recent_emotion_text(session_summary)
        if recent:
            sections["情感状态（近期）"] = [recent]
        demand_mode = self._infer_demand_mode(session_summary)
        sections["历史需求模式"] = self._smooth_demand_modes(
            sections.get("历史需求模式", []),
            demand_mode,
        )
        self.update(self._build_from_sections(sections))

    def add_confirmed_note(self, note: str, session_id: str) -> str:
        clean_note = " ".join(note.strip().split())
        if not clean_note:
            return self.read()

        content = self.read().rstrip()
        if clean_note in content:
            return content + "\n"

        line = f"- {datetime.now(UTC).date().isoformat()} · {clean_note}"
        marker = "## 近期确认偏好"
        if marker not in content:
            updated = f"{content}\n\n{marker}\n{line}\n"
        else:
            updated = re.sub(
                rf"({re.escape(marker)}\n)",
                rf"\1{line}\n",
                content,
                count=1,
            )
            updated = updated.rstrip() + "\n"
        self.update(updated)
        return updated

    def _build_from_sections(self, sections: dict[str, list[str]]) -> str:
        rebuilt = ["# 音乐风格画像"]
        for section in REQUIRED_SECTIONS:
            body = "\n".join(line.rstrip() for line in sections.get(section, [])).strip()
            if not body:
                body = REQUIRED_SECTIONS[section]
            rebuilt.append(f"## {section}\n{body}".rstrip())
        known = set(REQUIRED_SECTIONS)
        for section, body_lines in sections.items():
            if section in known:
                continue
            body = "\n".join(line.rstrip() for line in body_lines).strip()
            rebuilt.append(f"## {section}\n{body}".rstrip())
        return "\n\n".join(rebuilt).rstrip() + "\n"

    def _increment_ranked_counter(self, lines: list[str], label: str, limit: int = 10) -> list[str]:
        counts = self._counted_items(lines)
        counts[label] += 1
        ranked = counts.most_common(limit)
        return [f"{index}. {name}（{count}次）" for index, (name, count) in enumerate(ranked, 1)]

    def _counted_items(self, lines: list[str]) -> Counter[str]:
        counts: Counter[str] = Counter()
        for line in lines:
            item = re.sub(r"^[-\d.、\s]+", "", line.strip()).strip()
            if not item or "暂无" in item:
                continue
            match = re.match(r"(.+?)[（(](\d+)次[）)]$", item)
            if match:
                counts[match.group(1).strip()] += int(match.group(2))
            else:
                counts[item] += 1
        return counts

    def _infer_demand_mode(self, session_summary: dict[str, Any]) -> str:
        text = " ".join(
            str(session_summary.get(key, ""))
            for key in ("user_message", "surface_emotion", "deep_need", "mood_arc", "memory_note")
        )
        if re.search(r"宣泄|发泄|释放|痛快|崩溃|哭|愤怒|难受|emo", text, re.I):
            return "宣泄型"
        if re.search(r"提振|振作|开心|清醒|专注|学习|工作|改变|走出来|释然|疗愈|放松", text, re.I):
            return "处方型"
        return "陪伴型"

    def _smooth_demand_modes(self, lines: list[str], active_mode: str) -> list[str]:
        values = {"宣泄型": 20.0, "处方型": 50.0, "陪伴型": 30.0}
        for item in self._percent_rows(lines):
            name = str(item.get("name", ""))
            percent = item.get("percent")
            for key in values:
                if key in name and isinstance(percent, (int, float)):
                    values[key] = float(percent)
        for key in values:
            values[key] = values[key] * 0.9 + (10.0 if key == active_mode else 0.0)
        total = sum(values.values()) or 1.0
        normalized = {key: round(value / total * 100) for key, value in values.items()}
        drift = 100 - sum(normalized.values())
        normalized[active_mode] += drift
        return [
            f"- 宣泄型：{normalized['宣泄型']}%",
            f"- 处方型：{normalized['处方型']}%",
            f"- 陪伴型：{normalized['陪伴型']}%",
        ]

    def _recent_emotion_text(self, session_summary: dict[str, Any]) -> str:
        surface = str(session_summary.get("surface_emotion", "")).strip()
        deep_need = str(session_summary.get("deep_need", "")).strip()
        mood_arc = str(session_summary.get("mood_arc", "")).strip()
        parts = [part for part in (surface, deep_need, mood_arc) if part]
        if not parts:
            return ""
        return f"{datetime.now(UTC).date().isoformat()}：{' / '.join(parts[:3])}"

    def _strip_markdown_fence(self, content: str) -> str:
        text = content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()

    def _sections(self, content: str) -> dict[str, list[str]]:
        sections: dict[str, list[str]] = {}
        current = ""
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if line.startswith("## "):
                current = line[3:].strip()
                sections.setdefault(current, [])
                continue
            if current:
                sections[current].append(raw_line)
        return sections

    def _keywords(self, sections: dict[str, list[str]]) -> list[str]:
        lines = [line.strip().lstrip("-").strip() for line in sections.get("核心风格关键词", [])]
        joined = " / ".join(line for line in lines if line)
        return _split_items(joined)

    def _first_text(self, lines: list[str]) -> str:
        for line in lines:
            stripped = line.strip().lstrip("-").strip()
            if stripped:
                return stripped
        return ""

    def _bullets(self, lines: list[str]) -> list[str]:
        output = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("-"):
                output.append(stripped.lstrip("-").strip())
        return output

    def _demand_modes(self, lines: list[str]) -> list[dict[str, object]]:
        return self._percent_rows(lines)

    def _percent_rows(self, lines: list[str]) -> list[dict[str, object]]:
        modes = []
        for item in self._bullets(lines):
            match = re.match(r"(.+?)[：:]\s*(\d+(?:\.\d+)?)%", item)
            if match:
                modes.append({"name": match.group(1).strip(), "percent": float(match.group(2))})
            else:
                modes.append({"name": item, "percent": None})
        return modes

    def _ranked_items(self, lines: list[str]) -> list[str]:
        output = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            stripped = re.sub(r"^[-\d.、\s]+", "", stripped).strip()
            if stripped:
                output.append(stripped)
        return output
