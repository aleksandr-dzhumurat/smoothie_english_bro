import json
import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import NAMESPACE_URL, uuid5


DIALOG_CHUNK_LIMIT = 4000
SPEAKER_PREFIX = re.compile(r'^[^\S\r\n]*(?:me|them)[^\S\r\n]*:[^\S\r\n]*', re.IGNORECASE | re.MULTILINE)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DialogChunk:
    text: str
    begin_row: int
    end_row: int


def split_dialog_with_rows(text: str) -> list[DialogChunk]:
    """Pack whole phrases and retain their inclusive, one-based source rows."""
    chunks = []
    chunk = ''
    trimmed = text.lstrip()
    row = text.count('\n', 0, len(text) - len(trimmed)) + 1
    begin_row = end_row = row
    parts = re.split(r'(\n(?:[^\S\n]*\n)+)', trimmed.rstrip())
    phrases = parts[::2]
    separators = parts[1::2] + ['']
    for number, phrase in enumerate(phrases, start=1):
        if len(phrase) > DIALOG_CHUNK_LIMIT:
            raise ValueError(
                f'Phrase {number} has {len(phrase)} characters and cannot fit '
                f'within the {DIALOG_CHUNK_LIMIT}-character limit'
            )
        if chunk and len(chunk) + 2 + len(phrase) > DIALOG_CHUNK_LIMIT:
            chunks.append(DialogChunk(chunk, begin_row, end_row))
            chunk = ''
        if not chunk:
            begin_row = row
        chunk = f'{chunk}\n\n{phrase}' if chunk else phrase
        end_row = row + phrase.count('\n')
        row = end_row + separators[number - 1].count('\n')
    if chunk:
        chunks.append(DialogChunk(chunk, begin_row, end_row))
    return chunks


def _spoken_chunks(text: str) -> list[DialogChunk]:
    """Keep source chunk boundaries while removing labels from TTS text."""
    chunks = []
    for chunk in split_dialog_with_rows(text):
        speech = SPEAKER_PREFIX.sub('', chunk.text).strip()
        if speech:
            chunks.append(DialogChunk(speech, chunk.begin_row, chunk.end_row))
    return chunks


def split_dialog(text: str) -> list[str]:
    return [chunk.text for chunk in _spoken_chunks(text)]


def write_dialog_plan(dialog_path: Path, *, output_tag: str = '') -> Path:
    dialog_path = dialog_path.resolve()
    output_path = dialog_path.with_suffix(f'{output_tag}.dry-run.jsonl')
    if output_path == dialog_path:
        raise ValueError('The input path conflicts with the dry-run output path')
    chunks = _spoken_chunks(dialog_path.read_text(encoding='utf-8'))
    if not chunks:
        raise ValueError('The dialogue is empty')
    with output_path.open('w', encoding='utf-8') as log:
        for number, chunk in enumerate(chunks, start=1):
            record = {
                'number': number,
                'begin_row': chunk.begin_row,
                'end_row': chunk.end_row,
                'text': chunk.text,
            }
            log.write(json.dumps(record, ensure_ascii=False) + '\n')
    return output_path


def synthesize_dialog(
    dialog_path: Path,
    synthesize_chunk: Callable[[str, str], str],
    *,
    output_tag: str = '',
) -> Path:
    """Log completed chunks and join their MP3s in dialogue order."""
    dialog_path = dialog_path.resolve()
    logger.info('Reading dialogue from %s', dialog_path)
    chunks = split_dialog(dialog_path.read_text(encoding='utf-8'))
    if not chunks:
        raise ValueError('The dialogue is empty')
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        raise ValueError('FFmpeg is required to join dialogue audio')

    log_path = dialog_path.with_suffix(f'{output_tag}.chunks.jsonl')
    output_path = dialog_path.with_suffix(f'{output_tag}.mp3')
    if dialog_path in (log_path, output_path):
        raise ValueError('The input path conflicts with a dialogue output path')

    with tempfile.TemporaryDirectory(dir=dialog_path.parent) as temp_dir:
        work_dir = Path(temp_dir)
        inputs = []
        log_path.write_text('', encoding='utf-8')
        logger.info('Split dialogue into %d fragments. Writing journal to %s', len(chunks), log_path)
        for number, chunk in enumerate(chunks, start=1):
            started = monotonic()
            logger.info('Fragment %d/%d (%d characters)', number, len(chunks), len(chunk))
            audio_path = Path(synthesize_chunk(f'{dialog_path.stem} part {number}', chunk)).resolve()
            fragment_id = uuid5(NAMESPACE_URL, f'{dialog_path.as_uri()}#{number}/{audio_path.stem}')
            record = {'uuid': str(fragment_id), 'number': number, 'audio_path': str(audio_path)}
            with log_path.open('a', encoding='utf-8') as log:
                log.write(json.dumps(record, ensure_ascii=False) + '\n')
            inputs.extend(['-i', str(audio_path)])
            logger.info('Fragment %d/%d ready in %.1fs', number, len(chunks), monotonic() - started)

        joined_audio = work_dir / 'joined.mp3'
        started = monotonic()
        logger.info('Joining %d fragments with FFmpeg', len(chunks))
        subprocess.run(
            [ffmpeg, '-nostdin', '-v', 'error', *inputs,
             '-filter_complex', f'concat=n={len(chunks)}:v=0:a=1',
             '-c:a', 'libmp3lame', '-q:a', '2', str(joined_audio)],
            check=True,
        )
        joined_audio.replace(output_path)
        logger.info('FFmpeg finished in %.1fs', monotonic() - started)
    return output_path
