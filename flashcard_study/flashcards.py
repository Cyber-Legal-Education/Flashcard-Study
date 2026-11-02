"""Data and spreadsheet-import helpers for Flashcard Study."""

from __future__ import annotations

import csv
import io
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence


# Safety limits so a huge or malformed file cannot freeze the app.
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_CARDS_PER_IMPORT = 50_000


def _check_file(path: Path) -> None:
    if not path.is_file():
        raise ValueError("That file could not be found.")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("That file is larger than 25 MB, which is more than this app will import.")


@dataclass(frozen=True)
class Deck:
    id: int
    name: str
    card_count: int


@dataclass(frozen=True)
class Flashcard:
    id: int
    deck_id: int
    question: str
    answer: str
    position: int


def default_database_path() -> Path:
    """Return the per-user database path.

    Deliberately ignores XDG_DATA_HOME: snap-packaged editors such as VSCodium
    redirect it, which would give the app a different database depending on
    whether it was started from the editor or from the desktop icon.
    """
    return Path.home() / ".local" / "share" / "flashcard_study" / "flashcards.sqlite3"


class FlashcardDatabase:
    """SQLite persistence for decks and their flashcards."""

    def __init__(self, database_path: Optional[Path | str] = None) -> None:
        self.path = Path(database_path) if database_path else default_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()
        try:  # Keep the data private to this user (no-op on unsupported systems).
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS decks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    position INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_cards_deck_position
                    ON cards(deck_id, position, id);
                """
            )

    def list_decks(self) -> list[Deck]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT d.id, d.name, COUNT(c.id) AS card_count
                FROM decks AS d
                LEFT JOIN cards AS c ON c.deck_id = d.id
                GROUP BY d.id, d.name
                ORDER BY d.name COLLATE NOCASE
                """
            ).fetchall()
        return [Deck(row["id"], row["name"], row["card_count"]) for row in rows]

    def find_deck(self, name: str) -> Optional[Deck]:
        clean_name = name.strip()
        if not clean_name:
            return None
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT d.id, d.name, COUNT(c.id) AS card_count
                FROM decks AS d
                LEFT JOIN cards AS c ON c.deck_id = d.id
                WHERE d.name = ? COLLATE NOCASE
                GROUP BY d.id, d.name
                """,
                (clean_name,),
            ).fetchone()
        return Deck(row["id"], row["name"], row["card_count"]) if row else None

    def get_cards(self, deck_id: int) -> list[Flashcard]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT id, deck_id, question, answer, position
                FROM cards
                WHERE deck_id = ?
                ORDER BY position, id
                """,
                (deck_id,),
            ).fetchall()
        return [
            Flashcard(row["id"], row["deck_id"], row["question"], row["answer"], row["position"])
            for row in rows
        ]

    def import_cards(
        self,
        deck_name: str,
        entries: Iterable[tuple[str, str]],
        mode: str = "create",
    ) -> tuple[int, int]:
        """Import (question, answer) pairs.

        mode is one of: create, append, replace. Returns (deck_id, cards_imported).
        Existing decks are never silently overwritten.
        """
        clean_name = deck_name.strip()
        if not clean_name:
            raise ValueError("Enter a name for this deck.")
        if mode not in {"create", "append", "replace"}:
            raise ValueError("Import mode must be create, append, or replace.")

        cleaned_entries = []
        for question, answer in entries:
            clean_question = "" if question is None else str(question).strip()
            clean_answer = "" if answer is None else str(answer).strip()
            if clean_question and clean_answer:
                cleaned_entries.append((clean_question, clean_answer))
        if not cleaned_entries:
            raise ValueError("No usable flashcards were found. Each imported row needs both a question and an answer.")

        if len(cleaned_entries) > MAX_CARDS_PER_IMPORT:
            raise ValueError(f"Too many cards in one import (limit {MAX_CARDS_PER_IMPORT:,}).")

        with self._connection() as connection:
            existing = connection.execute(
                "SELECT id FROM decks WHERE name = ? COLLATE NOCASE", (clean_name,)
            ).fetchone()

            if existing and mode == "create":
                raise ValueError(f'A deck named "{clean_name}" already exists.')
            if not existing and mode in {"append", "replace"}:
                raise ValueError(f'The deck "{clean_name}" no longer exists. Please import again.')

            if existing:
                deck_id = int(existing["id"])
                if mode == "replace":
                    connection.execute("DELETE FROM cards WHERE deck_id = ?", (deck_id,))
            else:
                cursor = connection.execute("INSERT INTO decks (name) VALUES (?)", (clean_name,))
                deck_id = int(cursor.lastrowid)

            current_count = connection.execute(
                "SELECT COUNT(*) FROM cards WHERE deck_id = ?", (deck_id,)
            ).fetchone()[0]
            connection.executemany(
                "INSERT INTO cards (deck_id, question, answer, position) VALUES (?, ?, ?, ?)",
                [
                    (deck_id, question, answer, current_count + offset)
                    for offset, (question, answer) in enumerate(cleaned_entries)
                ],
            )

        return deck_id, len(cleaned_entries)

    def delete_deck(self, deck_id: int) -> None:
        with self._connection() as connection:
            connection.execute("DELETE FROM decks WHERE id = ?", (deck_id,))


def available_sheets(file_path: Path | str) -> list[str]:
    """Return worksheet names for Excel files, or a single CSV/TSV pseudo-sheet."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    _check_file(path)
    if suffix in {".csv", ".tsv"}:
        return ["Data"]
    if suffix in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Excel import requires openpyxl. Install it with: python3 -m pip install -r requirements.txt") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return list(workbook.sheetnames)
        finally:
            workbook.close()
    raise ValueError("Unsupported file type. Choose a .csv, .tsv, .xlsx, or .xlsm file.")


def load_table(file_path: Path | str, sheet_name: Optional[str] = None) -> list[list[str]]:
    """Load a CSV, TSV, XLSX, or XLSM worksheet as rows of strings."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    _check_file(path)

    if suffix in {".csv", ".tsv"}:
        text = None
        last_error = None
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                text = path.read_text(encoding=encoding)
                break
            except UnicodeDecodeError as exc:
                last_error = exc
        if text is None:
            raise ValueError(f"Could not decode the file as UTF-8 or Windows-1252: {last_error}")

        if suffix == ".tsv":
            delimiter = "\t"
        else:
            sample = text[:8192]
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        return [[_cell_text(value) for value in row] for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]

    if suffix in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Excel import requires openpyxl. Install it with: python3 -m pip install -r requirements.txt") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            selected_sheet = sheet_name or workbook.sheetnames[0]
            if selected_sheet not in workbook.sheetnames:
                raise ValueError(f'Worksheet "{selected_sheet}" was not found.')
            worksheet = workbook[selected_sheet]
            return [[_cell_text(value) for value in row] for row in worksheet.iter_rows(values_only=True)]
        finally:
            workbook.close()

    raise ValueError("Unsupported file type. Choose a .csv, .tsv, .xlsx, or .xlsm file.")


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def extract_entries(
    rows: Sequence[Sequence[str]],
    question_column: int,
    answer_column: int,
    first_row_is_header: bool,
) -> list[tuple[str, str]]:
    """Extract non-empty question/answer pairs from two selected columns."""
    if question_column < 0 or answer_column < 0:
        raise ValueError("Choose valid question and answer columns.")
    if question_column == answer_column:
        raise ValueError("The question and answer must come from different columns.")

    start = 1 if first_row_is_header else 0
    entries: list[tuple[str, str]] = []
    for row in rows[start:]:
        question = row[question_column].strip() if question_column < len(row) else ""
        answer = row[answer_column].strip() if answer_column < len(row) else ""
        if question and answer:
            entries.append((question, answer))
    return entries
