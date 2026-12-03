import asyncio
import os, base64, sys, wave
from pathlib import Path
from google.genai import Client
from google.genai.types import Content, GenerateContentConfig, Part, SpeechConfig, VoiceConfig, PrebuiltVoiceConfig

OUT = Path("/tmp/corpus2"); OUT.mkdir(exist_ok=True)

CLIPS = [
    ("pt_pt_1", "Adi, toca Raul Seixas", "Kore"),
    ("pt_en_1", "Adi, toca Pink Floyd", "Kore"),
    ("en_pt_1", "Adi, play Caetano Veloso", "Puck"),
    ("en_en_1", "Adi, play Pink Floyd", "Puck"),
    ("neg_overheard", "So then I told him the meeting is on Thursday", "Puck"),
]

async def main():
    # ⚠️ O PROJETO VEM DO AMBIENTE, não fica no código: um id de projeto GCP
    # não autentica nada, mas IDENTIFICA a conta de quem publica — e este repo
    # é público. Quem roda isto já tem `GOOGLE_PROJECT_ID` no `.env`.
    projeto = os.environ.get("GOOGLE_PROJECT_ID")
    if not projeto:
        raise SystemExit("defina GOOGLE_PROJECT_ID (veja .env.example)")
    client = Client(vertexai=True, project=projeto, location="us-central1")
    for name, text, voice in CLIPS:
        try:
            r = await asyncio.to_thread(
                client.models.generate_content,
                model="gemini-2.5-flash-preview-tts",
                contents=Content(role="user", parts=[Part.from_text(text=f"Say clearly: {text}")]),
                config=GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=SpeechConfig(voice_config=VoiceConfig(
                        prebuilt_voice_config=PrebuiltVoiceConfig(voice_name=voice))),
                ),
            )
            data = r.candidates[0].content.parts[0].inline_data.data
            # Gemini TTS returns raw PCM16 @24kHz; wrap as WAV.
            with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
                w.writeframes(data)
            print(f"  {name}: {len(data)//2/24000:.1f}s OK")
        except Exception as e:
            print(f"  {name}: FAILED {type(e).__name__}: {str(e)[:110]}")

asyncio.run(main())
