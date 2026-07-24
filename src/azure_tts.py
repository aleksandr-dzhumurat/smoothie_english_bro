import argparse
import hashlib
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from time import monotonic
from xml.sax.saxutils import escape

import httpx

from dialog_tts import synthesize_dialog as join_dialog
from dialog_tts import write_dialog_plan


# Only English voices are supported. Azure voice names include the locale.
VOICES = {
    'en-GB-SoniaNeural',
    'en-GB-RyanNeural',
    'en-US-JennyNeural',
    'en-US-GuyNeural',
}
DEFAULT_VOICE = 'en-GB-SoniaNeural'
DEFAULT_SPEED = 0.7
REQUEST_TIMEOUT = 30.0
AUDIO_DIR = Path(__file__).resolve().parents[1] / 'data' / 'audio'
logger = logging.getLogger(__name__)


def generate_speech(
    text_input: str,
    output_base_name: str,
    *,
    voice: str = DEFAULT_VOICE,
    speed: float = DEFAULT_SPEED,
) -> str | None:
    """Synthesize English speech with Azure and return the MP3 path."""
    if voice not in VOICES:
        raise ValueError(f'Unsupported Azure English voice: {voice}')
    if not 0.5 <= speed <= 2.0:
        raise ValueError('Azure speech speed must be between 0.5 and 2.0')
    if not text_input.strip():
        return None

    key = os.environ.get('AZURE_SPEECH_KEY', '').strip()
    region = os.environ.get('AZURE_SPEECH_REGION', '').strip()
    if not key or not region:
        logger.warning('tts_not_configured provider=azure missing_key=%s missing_region=%s', not key, not region)
        raise RuntimeError('Set AZURE_SPEECH_KEY and AZURE_SPEECH_REGION to enable Azure TTS')
    if not re.fullmatch(r'[a-z0-9-]+', region):
        raise ValueError('AZURE_SPEECH_REGION must be an Azure region identifier')

    locale = voice.rsplit('-', 1)[0]
    rate = f'{(speed - 1) * 100:+g}%'
    ssml = (
        f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{locale}">'
        f'<voice name="{voice}"><prosody rate="{rate}">{escape(text_input)}</prosody></voice>'
        '</speak>'
    )
    logger.info('Requesting Azure speech (region=%s, voice=%s, HTTP timeout=%gs)', region, voice, REQUEST_TIMEOUT)
    started = monotonic()
    response = httpx.post(
        f'https://{region}.tts.speech.microsoft.com/cognitiveservices/v1',
        content=ssml.encode('utf-8'),
        headers={
            'Ocp-Apim-Subscription-Key': key,
            'Content-Type': 'application/ssml+xml',
            'X-Microsoft-OutputFormat': 'audio-24khz-48kbitrate-mono-mp3',
            'User-Agent': 'smoothie-english-bro',
        },
        timeout=REQUEST_TIMEOUT,
    )
    logger.info('Azure responded with HTTP %d in %.1fs', response.status_code, monotonic() - started)
    if not response.is_success:
        logger.warning('tts_provider_failed provider=azure http_status=%s', response.status_code)
        response.raise_for_status()
    if not response.content:
        logger.warning('tts_no_audio provider=azure')
        return None

    file_name = f'{output_base_name}_0.mp3'
    Path(file_name).write_bytes(response.content)
    logger.info('tts_stream_completed provider=azure audio_bytes=%s', len(response.content))
    return file_name


def _synthesize_chunk(text: str) -> str:
    cache_key = hashlib.sha256(
        f'voice={DEFAULT_VOICE}\nspeed={DEFAULT_SPEED}\n{text}'.encode('utf-8')
    ).hexdigest()
    output_path = AUDIO_DIR / f'azure-{cache_key}.mp3'
    if output_path.is_file() and output_path.stat().st_size > 0:
        logger.info('Using cached MP3: %s', output_path)
        return str(output_path)

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=AUDIO_DIR) as temp_dir:
        audio_path = generate_speech(text, str(Path(temp_dir) / 'chunk'))
        if audio_path is None:
            raise RuntimeError('Azure returned empty audio')
        Path(audio_path).replace(output_path)
    return str(output_path)


def synthesize_dialog(dialog_path: Path) -> Path:
    def synthesize_chunk(_title: str, text: str) -> str:
        return _synthesize_chunk(text)

    return join_dialog(dialog_path, synthesize_chunk, output_tag='.azure')


def main() -> None:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description='Synthesize a dialogue with Azure Speech.')
    parser.add_argument('--dialog', required=True, type=Path, help='Path to the source dialogue')
    parser.add_argument('--dry-run', action='store_true', help='Write a JSONL chunk plan without generating audio')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    try:
        if args.dry_run:
            plan_path = write_dialog_plan(args.dialog, output_tag='.azure')
            print(f'Saved dialogue chunk plan to {plan_path}')
            return
        load_dotenv()
        output_path = synthesize_dialog(args.dialog)
    except httpx.TimeoutException as error:
        parser.exit(1, f'Azure Speech request timed out ({type(error).__name__}, HTTP timeout {REQUEST_TIMEOUT:g}s).\n')
    except (OSError, RuntimeError, ValueError, httpx.HTTPError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Saved dialogue audio to {output_path}')


if __name__ == '__main__':
    main()
