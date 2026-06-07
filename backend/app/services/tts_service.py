from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path

import httpx


TTS_PRESETS = {
    "radio_host": {
        "label": "\u7535\u53f0\u7537\u58f0\u00b7\u6c14\u53e3",
        "voice": "zh-CN-YunxiNeural",
        "style": "chat",
        "style_degree": 0.55,
        "rate": "-15%",
        "pitch": "-1%",
        "sentence_silence_ms": 360,
        "comma_silence_ms": 220,
        "leading_silence_ms": 220,
        "trailing_silence_ms": 320,
    },
}


class TTSService:
    def __init__(
        self,
        cache_dir: Path,
        azure_speech_key: str = "",
        azure_speech_region: str = "",
        azure_tts_voice: str = "zh-CN-YunxiNeural",
        azure_tts_style: str = "chat",
        azure_tts_style_degree: float = 0.55,
        azure_tts_role: str = "",
        azure_tts_rate: str = "-15%",
        azure_tts_pitch: str = "-1%",
        azure_tts_volume: str = "+0%",
        azure_tts_sentence_silence_ms: int = 360,
        azure_tts_output_format: str = "audio-24khz-96kbitrate-mono-mp3",
        azure_tts_preprocess: bool = True,
    ) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.azure_speech_key = azure_speech_key
        self.azure_speech_region = azure_speech_region
        self.azure_tts_voice = azure_tts_voice
        self.azure_tts_style = azure_tts_style
        self.azure_tts_style_degree = azure_tts_style_degree
        self.azure_tts_role = azure_tts_role
        self.azure_tts_rate = azure_tts_rate
        self.azure_tts_pitch = azure_tts_pitch
        self.azure_tts_volume = azure_tts_volume
        self.azure_tts_sentence_silence_ms = azure_tts_sentence_silence_ms
        self.azure_tts_output_format = azure_tts_output_format
        self.azure_tts_preprocess = azure_tts_preprocess

    @property
    def has_azure(self) -> bool:
        return bool(self.azure_speech_key and self.azure_speech_region)

    def preset_list(self) -> list[dict]:
        return [{"id": key, **value} for key, value in TTS_PRESETS.items()]

    async def synthesize(self, text: str, preset: str | None = None) -> dict:
        if not text.strip():
            return {"mode": "web_speech", "audio_url": None}
        if not self.has_azure:
            return {"mode": "web_speech", "audio_url": None}

        params = self._resolve_preset(preset)
        prepared = self._prepare_text(text) if self.azure_tts_preprocess else text.strip()
        cache_fingerprint = "|".join(
            [
                prepared,
                params["voice"],
                params["style"],
                str(params["style_degree"]),
                self.azure_tts_role,
                params["rate"],
                params["pitch"],
                self.azure_tts_volume,
                str(params["sentence_silence_ms"]),
                str(params["comma_silence_ms"]),
                str(params["leading_silence_ms"]),
                str(params["trailing_silence_ms"]),
                self.azure_tts_output_format,
            ]
        )
        key = hashlib.sha1(cache_fingerprint.encode("utf-8")).hexdigest()  # nosec B324
        out_file = self.cache_dir / f"{key}.mp3"
        if out_file.exists():
            return {"mode": "azure", "audio_url": f"/cache/tts/{out_file.name}", "preset": preset}

        ssml = self._build_ssml(prepared, params)
        url = f"https://{self.azure_speech_region}.tts.speech.microsoft.com/cognitiveservices/v1"
        headers = {
            "Ocp-Apim-Subscription-Key": self.azure_speech_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": self.azure_tts_output_format,
            "User-Agent": "ai-dj-radio",
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, content=ssml.encode("utf-8"), headers=headers)
        if resp.status_code >= 400:
            return {"mode": "web_speech", "audio_url": None, "preset": preset, "status_code": resp.status_code}

        out_file.write_bytes(resp.content)
        return {"mode": "azure", "audio_url": f"/cache/tts/{out_file.name}", "preset": preset}

    def _resolve_preset(self, preset: str | None) -> dict:
        selected = TTS_PRESETS.get(preset or "", {})
        return {
            "voice": selected.get("voice", self.azure_tts_voice),
            "style": selected.get("style", self.azure_tts_style),
            "style_degree": selected.get("style_degree", self.azure_tts_style_degree),
            "rate": selected.get("rate", self.azure_tts_rate),
            "pitch": selected.get("pitch", self.azure_tts_pitch),
            "sentence_silence_ms": selected.get(
                "sentence_silence_ms",
                self.azure_tts_sentence_silence_ms,
            ),
            "comma_silence_ms": selected.get("comma_silence_ms", 220),
            "leading_silence_ms": selected.get("leading_silence_ms", 220),
            "trailing_silence_ms": selected.get("trailing_silence_ms", 320),
        }

    def _prepare_text(self, text: str) -> str:
        t = text.strip()
        t = re.sub(r"\s+", " ", t)
        t = t.replace("...", "。")
        t = t.replace("——", "，")
        t = t.replace("~", "。")
        # Electric-radio delivery works better when long commas become audible breaths.
        t = re.sub(r"([，、])", r"\1 ", t)
        return t

    def _build_ssml(self, text: str, params: dict) -> str:
        ssml_content = self._text_to_ssml_content(
            text,
            int(params["sentence_silence_ms"]),
            int(params["comma_silence_ms"]),
        )
        style_attr = f" style='{params['style']}'" if params["style"] else ""
        style_degree_attr = f" styledegree='{params['style_degree']}'" if params["style"] else ""
        role_attr = f" role='{self.azure_tts_role}'" if self.azure_tts_role else ""
        return (
            "<speak version='1.0' xml:lang='zh-CN' "
            "xmlns='http://www.w3.org/2001/10/synthesis' "
            "xmlns:mstts='http://www.w3.org/2001/mstts'>"
            f"<voice name='{params['voice']}'>"
            f"<mstts:express-as{style_attr}{style_degree_attr}{role_attr}>"
            f"<mstts:silence type='Sentenceboundary' value='{params['sentence_silence_ms']}ms'/>"
            f"<prosody rate='{params['rate']}' pitch='{params['pitch']}' volume='{self.azure_tts_volume}'>"
            f"<break time='{params['leading_silence_ms']}ms'/>{ssml_content}"
            f"<break time='{params['trailing_silence_ms']}ms'/>"
            "</prosody>"
            "</mstts:express-as>"
            "</voice>"
            "</speak>"
        )

    def _text_to_ssml_content(self, text: str, sentence_silence_ms: int, comma_silence_ms: int) -> str:
        parts = re.split(r"([。！？!?；;])", text)
        chunks = []
        for index in range(0, len(parts), 2):
            sentence = parts[index].strip()
            punct = parts[index + 1] if index + 1 < len(parts) else ""
            if not sentence:
                continue
            chunks.append(self._phrase_with_micro_pauses(f"{sentence}{punct}", comma_silence_ms))
        if not chunks:
            return html.escape(text, quote=False)
        pause = max(160, min(420, sentence_silence_ms))
        return f"<break time='{pause}ms'/>".join(chunks)

    def _phrase_with_micro_pauses(self, sentence: str, comma_silence_ms: int) -> str:
        tokens = re.split(r"([，、,])", sentence)
        output = []
        for index in range(0, len(tokens), 2):
            phrase = tokens[index].strip()
            punct = tokens[index + 1] if index + 1 < len(tokens) else ""
            if not phrase:
                continue
            output.append(html.escape(f"{phrase}{punct}", quote=False))
        pause = max(100, min(280, comma_silence_ms))
        return f"<break time='{pause}ms'/>".join(output)
