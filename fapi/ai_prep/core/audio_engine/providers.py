"""
Transcription Provider Abstraction Layer for AI Prep Audio Engine.

Supports configurable transcription providers:
- whisper (Faster-Whisper local backend - default)
- socket (Socket/WebSocket streaming STT adapter)
- browser (Browser Web Speech API / frontend STT adapter)
- openai (OpenAI Whisper-1 cloud API)
- openrouter (OpenRouter fish-audio/transcribe-2-pro:free cloud API)
"""
import base64
import os
import logging
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, ClassVar

import httpx

from .stt import transcribe_audio

logger = logging.getLogger("wbl.ai_prep.audio_engine.providers")


class TranscriptionProviderError(Exception):
    """Base exception for transcription provider failures."""
    pass


class InvalidProviderConfigError(TranscriptionProviderError):
    """Raised when an unsupported provider name is specified in configuration."""
    pass


class BaseTranscriptionProvider(ABC):
    """
    Abstract base interface for all transcription providers.
    Every provider must return a normalized dictionary:
    {
        "transcript_text": str,
        "word_timestamps": List[Dict[str, Any]],
        "duration": float
    }
    """
    provider_name: ClassVar[str] = "base"

    @abstractmethod
    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "distil-small.en",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Transcribe audio or adapt pre-generated transcript into normalized structure."""
        pass


class WhisperTranscriptionProvider(BaseTranscriptionProvider):
    """Primary provider using Faster-Whisper locally on CPU/GPU."""
    provider_name: ClassVar[str] = "whisper"

    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "distil-small.en",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        # Reuse precomputed transcript and word timestamps if provided (skips redundant Whisper run)
        if precomputed_transcript_text is not None and precomputed_word_timestamps is not None:
            logger.info("[WhisperProvider] Reusing precomputed live STT transcript & word timestamps (skipping duplicate Whisper run)")
            return {
                "transcript_text": precomputed_transcript_text,
                "word_timestamps": precomputed_word_timestamps,
                "duration": kwargs.get("duration", 0.0),
            }

        if not audio_path or not os.path.exists(audio_path):
            raise FileNotFoundError(f"WhisperProvider requires a valid audio_path. Given: {audio_path}")

        logger.info(f"[WhisperProvider] Transcribing audio file: {audio_path} (model: {model_size})")
        try:
            result = transcribe_audio(audio_path=audio_path, model_size=model_size)
            return {
                "transcript_text": result.get("transcript_text", ""),
                "word_timestamps": result.get("word_timestamps", []),
                "duration": result.get("duration", 0.0),
            }
        except Exception as e:
            logger.error(f"[WhisperProvider] Transcription failed for {audio_path}: {e}", exc_info=True)
            raise TranscriptionProviderError(f"Whisper transcription failed: {str(e)}") from e


class SocketTranscriptionProvider(BaseTranscriptionProvider):
    """
    Adapter for Socket / WebSocket streaming transcription.
    Connects to external or internal WebSocket STT streaming services.
    """
    provider_name: ClassVar[str] = "socket"

    def __init__(self, socket_endpoint: Optional[str] = None):
        self.socket_endpoint = socket_endpoint or os.getenv("SOCKET_STT_ENDPOINT", "ws://localhost:8080/stt")

    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "base",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        # If the socket service pushed completed results during the session, adapt them
        if precomputed_transcript_text is not None:
            logger.info("[SocketProvider] Consuming completed transcript stream from socket session")
            return {
                "transcript_text": precomputed_transcript_text,
                "word_timestamps": precomputed_word_timestamps or [],
                "duration": kwargs.get("duration", 0.0),
            }

        logger.warning(
            f"[SocketProvider] Live Socket STT service integration point reached. "
            f"Configured endpoint: {self.socket_endpoint}. Audio file: {audio_path}."
        )
        raise TranscriptionProviderError(
            "SocketProvider: Live WebSocket STT streaming service is not connected yet."
        )


class BrowserTranscriptionProvider(BaseTranscriptionProvider):
    """
    Consumes browser-generated transcripts (e.g. Web Speech API) sent by the frontend.
    Avoids running duplicate backend STT when browser transcript is provided.
    """
    provider_name: ClassVar[str] = "browser"

    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "base",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        if precomputed_transcript_text is None or precomputed_transcript_text == "":
            logger.warning("[BrowserProvider] No browser-generated transcript was supplied in request.")
            return {
                "transcript_text": "",
                "word_timestamps": [],
                "duration": 0.0
            }

        logger.info(f"[BrowserProvider] Successfully consuming browser transcript ({len(precomputed_transcript_text)} chars)")
        return {
            "transcript_text": precomputed_transcript_text,
            "word_timestamps": precomputed_word_timestamps or [],
            "duration": kwargs.get("duration", 0.0),
        }


class OpenAIWhisperProvider(BaseTranscriptionProvider):
    """
    Transcription provider using OpenAI's cloud Whisper API (whisper-1).
    Offloads heavy model execution from container memory to OpenAI.
    Supports candidate-supplied API keys for zero-company cost.
    """
    provider_name: ClassVar[str] = "openai"

    def __init__(self, default_api_key: Optional[str] = None):
        self.default_api_key = default_api_key

    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "whisper-1",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        if precomputed_transcript_text is not None and precomputed_word_timestamps is not None:
            logger.info("[OpenAIWhisperProvider] Reusing precomputed transcript & timestamps")
            return {
                "transcript_text": precomputed_transcript_text,
                "word_timestamps": precomputed_word_timestamps,
                "duration": kwargs.get("duration", 0.0),
            }

        if not audio_path or not os.path.exists(audio_path):
            raise FileNotFoundError(f"OpenAIWhisperProvider requires a valid audio_path. Given: {audio_path}")

        api_key = kwargs.get("openai_api_key") or kwargs.get("api_key") or self.default_api_key or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise TranscriptionProviderError(
                "OpenAI API key is required for OpenAI Whisper transcription. "
                "Please configure candidate's OpenAI API key."
            )

        from openai import OpenAI

        technical_prompt = (
            "The candidate is answering technical interview questions on software engineering, system design, "
            "Generative AI, RAG, and Agentic AI systems. "
            "Technical vocabulary: FastAPI, Milvus, LangChain, LangGraph, ArgoCD, Kubernetes, MLOps, AWS Bedrock, "
            "Claude Sonnet, Docling, Terraform, microservices, PyTorch, SageMaker, Lambda, S3, ECS, CI/CD."
        )

        try:
            logger.info("[OpenAIWhisperProvider] Calling OpenAI Whisper-1 cloud API for '%s' using candidate API key", audio_path)
            client = OpenAI(api_key=api_key)
            with open(audio_path, "rb") as f:
                response = client.audio.transcriptions.create(
                    model="whisper-1",
                    file=f,
                    response_format="verbose_json",
                    timestamp_granularities=["word"],
                    prompt=technical_prompt,
                    language="en",
                )

            full_text = getattr(response, "text", "") or ""
            duration = getattr(response, "duration", 0.0) or 0.0
            logger.info(
                "[OpenAIWhisperProvider] Successfully transcribed %d words (duration: %.1fs) via OpenAI Whisper-1 cloud model",
                len(full_text.split()),
                duration,
            )

            word_timestamps: List[Dict[str, Any]] = []
            raw_words = getattr(response, "words", None)
            if raw_words:
                for w in raw_words:
                    word_str = w.get("word") if isinstance(w, dict) else getattr(w, "word", "")
                    start_val = w.get("start", 0.0) if isinstance(w, dict) else getattr(w, "start", 0.0)
                    end_val = w.get("end", 0.0) if isinstance(w, dict) else getattr(w, "end", 0.0)
                    if word_str and str(word_str).strip():
                        word_timestamps.append({
                            "word": str(word_str).strip(),
                            "start": round(float(start_val), 2),
                            "end": round(float(end_val), 2),
                        })

            return {
                "transcript_text": full_text,
                "word_timestamps": word_timestamps,
                "duration": duration,
            }
        except Exception as exc:
            logger.error(f"[OpenAIWhisperProvider] OpenAI Whisper transcription failed for {audio_path}: {exc}", exc_info=True)
            raise TranscriptionProviderError(f"OpenAI Whisper transcription failed: {str(exc)}") from exc


class OpenRouterTranscriptionProvider(BaseTranscriptionProvider):
    """
    Transcription provider using OpenRouter's hosted STT API with
    ``fish-audio/transcribe-2-pro:free`` and the candidate's OpenRouter API key.
    Strictly calls OpenRouter's cloud HTTPS endpoint (no local model downloads).
    """

    provider_name: ClassVar[str] = "openrouter"
    DEFAULT_MODEL: ClassVar[str] = "fish-audio/transcribe-2-pro:free"
    SUPPORTED_FORMATS: ClassVar[frozenset] = frozenset(
        {"wav", "mp3", "flac", "m4a", "ogg", "webm", "aac"}
    )

    def __init__(self, default_api_key: Optional[str] = None):
        self.default_api_key = default_api_key

    @staticmethod
    def _extract_word_timestamps(data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Extract normalized word-level timestamps when returned by OpenRouter."""
        word_timestamps: List[Dict[str, Any]] = []
        raw_words = data.get("words")
        if not raw_words and isinstance(data.get("segments"), list):
            collected: List[Any] = []
            for seg in data["segments"]:
                if isinstance(seg, dict) and isinstance(seg.get("words"), list):
                    collected.extend(seg["words"])
            raw_words = collected

        if raw_words and isinstance(raw_words, list):
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                word_str = str(w.get("word") or w.get("text") or "").strip()
                if not word_str:
                    continue
                start_val = float(w.get("start", 0.0) or 0.0)
                end_val = float(w.get("end", start_val) or start_val)
                word_timestamps.append(
                    {
                        "word": word_str,
                        "start": round(start_val, 2),
                        "end": round(max(start_val, end_val), 2),
                    }
                )
        return word_timestamps

    def transcribe(
        self,
        audio_path: Optional[str] = None,
        model_size: str = "fish-audio/transcribe-2-pro:free",
        precomputed_transcript_text: Optional[str] = None,
        precomputed_word_timestamps: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        if precomputed_transcript_text is not None and precomputed_word_timestamps is not None:
            logger.info("[OpenRouterSTTProvider] Reusing precomputed transcript & timestamps")
            return {
                "transcript_text": precomputed_transcript_text,
                "word_timestamps": precomputed_word_timestamps,
                "duration": kwargs.get("duration", 0.0),
            }

        if not audio_path or not os.path.exists(audio_path):
            raise FileNotFoundError(
                f"OpenRouterTranscriptionProvider requires a valid audio_path. Given: {audio_path}"
            )

        api_key = (
            kwargs.get("openrouter_api_key")
            or kwargs.get("api_key")
            or kwargs.get("openai_api_key")
            or self.default_api_key
            or os.getenv("OPENROUTER_API_KEY")
        )
        api_key = (api_key or "").strip()
        if not api_key:
            raise TranscriptionProviderError(
                "OpenRouter API key is required for OpenRouter Free transcription. "
                "Please configure candidate's OpenRouter API key."
            )

        ext = os.path.splitext(audio_path)[1].lstrip(".").lower()
        audio_format = ext if ext in self.SUPPORTED_FORMATS else "wav"

        base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        endpoint = f"{base_url}/audio/transcriptions"
        model_id = self.DEFAULT_MODEL

        try:
            with open(audio_path, "rb") as f:
                audio_b64 = base64.b64encode(f.read()).decode("utf-8")

            logger.info(
                "[OpenRouterSTTProvider] Calling OpenRouter '%s' for '%s' (format=%s)",
                model_id,
                audio_path,
                audio_format,
            )
            payload = {
                "model": model_id,
                "input_audio": {
                    "data": audio_b64,
                    "format": audio_format,
                },
            }
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": os.getenv("OPENROUTER_SITE_URL", "https://wbl.com"),
                "X-OpenRouter-Title": "AIPrep Audio Engine",
                "X-Title": "AIPrep Audio Engine",
            }
            with httpx.Client(timeout=120.0) as client:
                resp = client.post(endpoint, headers=headers, json=payload)

            if resp.status_code != 200:
                detail = resp.text[:500]
                try:
                    detail = resp.json().get("error", {}).get("message") or detail
                except Exception:
                    pass
                raise TranscriptionProviderError(
                    f"OpenRouter transcription HTTP {resp.status_code}: {detail}"
                )

            data = resp.json() if resp.content else {}
            if not isinstance(data, dict):
                data = {}

            full_text = (data.get("text") or data.get("transcript") or "").strip()
            if not full_text and isinstance(data.get("choices"), list) and data["choices"]:
                msg = data["choices"][0].get("message") or {}
                full_text = str(msg.get("content") or "").strip()

            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            duration = float(data.get("duration") or usage.get("seconds") or 0.0)
            word_timestamps = self._extract_word_timestamps(data)

            logger.info(
                "[OpenRouterSTTProvider] Successfully transcribed %d words (duration: %.1fs, timestamps: %d) via %s",
                len(full_text.split()),
                duration,
                len(word_timestamps),
                model_id,
            )
            return {
                "transcript_text": full_text,
                "word_timestamps": word_timestamps,
                "duration": duration,
            }
        except TranscriptionProviderError:
            raise
        except Exception as exc:
            logger.error(
                "[OpenRouterSTTProvider] OpenRouter transcription failed for %s: %s",
                audio_path,
                exc,
                exc_info=True,
            )
            raise TranscriptionProviderError(f"OpenRouter transcription failed: {str(exc)}") from exc


# Registry of supported providers
PROVIDER_REGISTRY = {
    "whisper": WhisperTranscriptionProvider,
    "socket": SocketTranscriptionProvider,
    "browser": BrowserTranscriptionProvider,
    "openai": OpenAIWhisperProvider,
    "openai_whisper": OpenAIWhisperProvider,
    "openrouter": OpenRouterTranscriptionProvider,
    "fish_audio": OpenRouterTranscriptionProvider,
}

_PROVIDER_CACHE: Dict[str, BaseTranscriptionProvider] = {}


def get_transcription_provider(provider_name: Optional[str] = None) -> BaseTranscriptionProvider:
    """
    Factory to instantiate/retrieve the configured transcription provider (singleton cached).
    Reads TRANSCRIPTION_PROVIDER from environment if not explicitly passed.
    """
    selected = (provider_name or os.getenv("TRANSCRIPTION_PROVIDER", "whisper")).strip().lower()
    
    if selected not in _PROVIDER_CACHE:
        provider_cls = PROVIDER_REGISTRY.get(selected)
        if not provider_cls:
            valid_options = ", ".join(PROVIDER_REGISTRY.keys())
            raise InvalidProviderConfigError(
                f"Unsupported TRANSCRIPTION_PROVIDER: '{selected}'. Supported providers are: [{valid_options}]"
            )
        _PROVIDER_CACHE[selected] = provider_cls()
        logger.info(f"Initialized & Cached Transcription Provider: '{selected}'")

    return _PROVIDER_CACHE[selected]
