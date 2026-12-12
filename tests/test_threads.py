"""The lock model: PDFium is not thread-safe, so every call into it takes one process-wide lock,
per call. Two threads reading at once must get exactly what one thread gets alone."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from pdf_evidence import open_pdf
from tests import pdf_fixtures

ROUNDS = 15


def _read(path: Path) -> tuple:
    with open_pdf(path) as doc:
        words = tuple((w.text, w.bbox) for w in doc.words(0))
        text = doc.text(0)
        pixels = hashlib.sha256(doc.render_image(0, 100).tobytes()).hexdigest()
        images = repr(doc.images(0))
    return words, text, pixels, images


def _run_together(paths: list[Path]) -> list[list[tuple]]:
    results: list[list[tuple]] = [[] for _ in paths]
    errors: list[BaseException] = []
    start = threading.Barrier(len(paths))

    def work(i: int, path: Path) -> None:
        try:
            start.wait()
            for _ in range(ROUNDS):
                results[i].append(_read(path))
        except BaseException as exc:  # reported below, not lost in the thread
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i, p)) for i, p in enumerate(paths)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors, errors
    return results


def _fixtures(tmp_path: Path) -> tuple[Path, Path]:
    a, b = tmp_path / "flowsheet.pdf", tmp_path / "images.pdf"
    a.write_bytes(pdf_fixtures.FIXTURES["flowsheet.pdf"]())
    b.write_bytes(pdf_fixtures.FIXTURES["images.pdf"]())
    return a, b


def test_two_threads_reading_different_documents(tmp_path):
    a, b = _fixtures(tmp_path)
    alone = [_read(a), _read(b)]
    together = _run_together([a, b])
    for expected, rounds in zip(alone, together):
        assert len(rounds) == ROUNDS and all(r == expected for r in rounds)


def test_two_threads_reading_the_same_document(tmp_path):
    a, _ = _fixtures(tmp_path)
    alone = _read(a)
    for rounds in _run_together([a, a]):
        assert len(rounds) == ROUNDS and all(r == alone for r in rounds)


def test_two_threads_sharing_one_open_document(tmp_path):
    a, _ = _fixtures(tmp_path)
    with open_pdf(a) as doc:
        alone = tuple((w.text, w.bbox) for w in doc.words(0))
        seen: list[tuple] = []
        start = threading.Barrier(2)

        def work() -> None:
            start.wait()
            for _ in range(ROUNDS):
                seen.append(tuple((w.text, w.bbox) for w in doc.words(0)))

        threads = [threading.Thread(target=work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
    assert len(seen) == 2 * ROUNDS and all(s == alone for s in seen)
