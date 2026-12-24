"""Check that your Deepgram key works, from the command line, before opening the console.

python -m sahayak.voice check                      # say a sentence, then listen to it again
python -m sahayak.voice check --wav call.wav       # also transcribe a recording of your own
python -m sahayak.voice check --wav call.wav --language hi

The first one needs no microphone: the speech it makes is fed straight back in, so it proves the
key, both models and the network path in a few seconds. The recording is how you find out how well
Hinglish comes through, which depends on the model and on your accent, so listen for yourself.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import wave
from pathlib import Path

import httpx

from sahayak.core.config import Settings, get_settings
from sahayak.voice import VoiceUnavailable, build_voice
from sahayak.voice.types import SpeechToText

PHRASE = "Hello, this is Sahayak. How can I help you today?"
CHUNK_SECONDS = 0.1  # how much audio is sent at a time, as a microphone would


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sahayak.voice", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="try the speech provider with your key")
    check.add_argument("--wav", type=Path, help="a 16-bit mono WAV recording to transcribe")
    check.add_argument("--language", choices=["multi", "en", "hi"], help="what to listen for")
    return parser


def _read_wav(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
            raise SystemExit(
                f"{path}: needs 16-bit mono audio (try: ffmpeg -i in.m4a -ac 1 out.wav)"
            )
        return wav.readframes(wav.getnframes()), wav.getframerate()


async def transcribe(
    stt: SpeechToText, audio: bytes, *, language: str, sample_rate: int
) -> list[str]:
    """Send ``audio`` as a live stream and return the finished sentences, in order."""
    stream = await stt.open(language=language, sample_rate=sample_rate)
    step = int(sample_rate * 2 * CHUNK_SECONDS)
    sentences: list[str] = []

    async def listen() -> None:
        async for event in stream.events():
            if event.kind == "final" and event.text:
                sentences.append(event.text)

    reader = asyncio.create_task(listen())
    try:
        for start in range(0, len(audio), step):
            await stream.send(audio[start : start + step])
            await asyncio.sleep(CHUNK_SECONDS / 2)  # faster than real time, still a stream
        await stream.send(bytes(step * 5))  # a little silence so the last words are finished
        await stream.close()
        await asyncio.wait_for(reader, timeout=15)
    finally:
        reader.cancel()
    return sentences


async def _speak(settings: Settings, http: httpx.AsyncClient) -> bytes | None:
    voice = build_voice(settings, http)
    assert voice.tts is not None
    started = time.monotonic()
    first: float | None = None
    audio = bytearray()
    async for chunk in voice.tts.stream(PHRASE):
        if first is None:
            first = time.monotonic() - started
        audio.extend(chunk)
    print(
        f"  speech: {len(audio):,} bytes of audio, first sound after {first or 0:.2f}s, "
        f"whole sentence after {time.monotonic() - started:.2f}s ({voice.tts.name})"
    )
    return bytes(audio) or None


async def check(wav: Path | None, language: str | None) -> int:
    settings = get_settings()
    language = language or settings.deepgram_stt_language
    if settings.deepgram_api_key is None:
        print(
            "No SAHAYAK_DEEPGRAM_API_KEY in your .env, so the console will use the browser's voice."
        )
        print("That is a fine way to run: nothing to fix. Add a key only if you want Deepgram.")
        return 0
    print(
        f"Deepgram: listening with {settings.deepgram_stt_model} ({language}), "
        f"speaking with {settings.deepgram_tts_model}"
    )
    failed = False
    async with httpx.AsyncClient(timeout=30) as http:
        voice = build_voice(settings, http)
        assert voice.stt is not None
        try:
            print("Speaking a sentence...")
            audio = await _speak(settings, http)
            if audio:
                print("Listening to it again...")
                heard = await transcribe(voice.stt, audio, language="en", sample_rate=24_000)
                print(f'  heard: "{" ".join(heard)}"' if heard else "  heard nothing")
                failed = failed or not heard
            if wav:
                data, rate = _read_wav(wav)
                seconds = len(data) / (rate * 2)
                print(f"Transcribing {wav.name} ({seconds:.1f}s, language {language})...")
                started = time.monotonic()
                heard = await transcribe(voice.stt, data, language=language, sample_rate=rate)
                for sentence in heard:
                    print(f"  > {sentence}")
                if not heard:
                    print("  heard nothing")
                    failed = True
                print(f"  done in {time.monotonic() - started:.1f}s")
        except VoiceUnavailable as error:
            print(f"Failed: {error.message} [{error.code}]")
            return 1
        except TimeoutError:
            print("Failed: Deepgram did not answer in time.")
            return 1
    print("Something is off, see above." if failed else "Voice works.")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return asyncio.run(check(args.wav, args.language))


if __name__ == "__main__":
    sys.exit(main())
