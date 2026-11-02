"""Data and spreadsheet-import helpers for Flashcard Study.

Security/performance notes
--------------------------
* Imported files are untrusted input. They are read once, with a hard size cap,
  from the already-opened file handle (no check-then-open gap), and only regular
  files are accepted (a FIFO or device file can never hang the app).
* Excel files are zip archives: the archive is inspected *before* parsing so a
  "zip bomb" is rejected, and XML parsing requires the ``defusedxml`` package.
* Row, column, cell-size and card-count limits keep memory use bounded no matter
  what a file claims about itself (e.g. a spoofed sheet dimension).
* All SQL uses bound parameters. Nothing from a file is ever executed.
* The database lives in a private (0700) folder and is never world-readable.
"""

from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import stat
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

# ---------------------------------------------------------------- limits ----
MAX_FILE_BYTES = 25 * 1024 * 1024            # size of the file on disk
MAX_UNCOMPRESSED_BYTES = 150 * 1024 * 1024   # .xlsx/.xlsm: total size once unzipped
MAX_ZIP_MEMBERS = 1_000                      # .xlsx/.xlsm: number of files inside
MAX_ROWS = 100_000                           # rows read from a sheet
MAX_BLANK_ROW_RUN = 10_000                   # stop after this many empty rows in a row
MAX_COLUMNS = 50                             # only the first 50 columns are read
MAX_CARDS_PER_IMPORT = 50_000
MAX_FIELD_CHARS = 4_000                      # longer question/answer text is shortened
MAX_DECK_NAME_CHARS = 100

# C0 control characters except tab (\x09), newline (\x0a) and carriage return (\x0d).
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_UNSUPPORTED = "Unsupported file type. Choose a .csv, .tsv, .xlsx, or .xlsm file."
_EXCEL_HELP = "Install it with: python3 -m pip install -r requirements.txt"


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


# ------------------------------------------------------------ text hygiene ----
def _clean_text(value: object, limit: int = MAX_FIELD_CHARS) -> str:
    """Return trimmed text without control characters, shortened to ``limit``."""
    if value is None:
        return ""
    text = _CONTROL_CHARS.sub("", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _clean_deck_name(name: object) -> str:
    """Single-line, control-character-free deck name (whitespace collapsed)."""
    if name is None:
        return ""
    return " ".join(_CONTROL_CHARS.sub("", str(name)).split())


# --------------------------------------------------------------- locations ----
def default_database_path() -> Path:
    """Return the per-user database path.

    Deliberately ignores XDG_DATA_HOME: snap-packaged editors such as VSCodium
    redirect it, which would give the app a different database depending on
    whether it was started from the editor or from the desktop icon.
    """
    return Path.home() / ".local" / "share" / "flashcard_study" / "flashcards.sqlite3"


# ---------------------------------------------------------------- database ----
class FlashcardDatabase:
    """SQLite persistence for decks and their flashcards."""

    def __init__(self, database_path: Optional[Path | str] = None) -> None:
        using_default = database_path is None
        self.path = default_database_path() if using_default else Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if using_default:
            # Only ever tighten permissions on the folder this app owns.
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
        # Create the file privately *before* SQLite does, so it is never even
        # briefly readable by other users.
        try:
            os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        except OSError as exc:
            raise RuntimeError(f"Cannot create the database file: {exc.strerror or exc}") from exc
        self._initialize()
        try:  # Also fix up a file created by an older version.
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA secure_delete = ON")   # overwrite deleted cards on disk
        connection.execute("PRAGMA trusted_schema = OFF")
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
        clean_name = _clean_deck_name(name)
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
        Existing decks are never silently overwritten. Text is cleaned of control
        characters and shortened to MAX_FIELD_CHARS.
        """
        clean_name = _clean_deck_name(deck_name)
        if not clean_name:
            raise ValueError("Enter a name for this deck.")
        if len(clean_name) > MAX_DECK_NAME_CHARS:
            raise ValueError(f"Deck names are limited to {MAX_DECK_NAME_CHARS} characters.")
        if mode not in {"create", "append", "replace"}:
            raise ValueError("Import mode must be create, append, or replace.")

        cleaned_entries: list[tuple[str, str]] = []
        for question, answer in entries:
            clean_question = _clean_text(question)
            clean_answer = _clean_text(answer)
            if clean_question and clean_answer:
                cleaned_entries.append((clean_question, clean_answer))
                if len(cleaned_entries) > MAX_CARDS_PER_IMPORT:
                    raise ValueError(f"Too many cards in one import (limit {MAX_CARDS_PER_IMPORT:,}).")
        if not cleaned_entries:
            raise ValueError("No usable flashcards were found. Each imported row needs both a question and an answer.")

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


# ------------------------------------------------------------ file reading ----
def _read_file_bytes(file_path: Path | str) -> tuple[Path, bytes]:
    """Read a regular file of at most MAX_FILE_BYTES, safely.

    The size/type checks use the *open* handle, so the file cannot change
    between the check and the read. O_NONBLOCK stops a FIFO from blocking open().
    """
    path = Path(file_path)
    too_big = f"That file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB, which is more than this app will import."
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise ValueError(f"Could not open the file: {exc.strerror or exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Choose a regular file (not a folder or a device).")
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError(too_big)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as handle:
        try:
            data = handle.read(MAX_FILE_BYTES + 1)   # hard stop even if the file grows
        except OSError as exc:
            raise ValueError(f"Could not read the file: {exc.strerror or exc}") from exc
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(too_big)
    return path, data


def _check_zip_container(data: bytes) -> None:
    """Reject zip bombs before any decompression or XML parsing happens."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise ValueError("That file is not a valid Excel workbook.") from exc
    if len(members) > MAX_ZIP_MEMBERS:
        raise ValueError("That Excel workbook contains too many internal files to import safely.")
    if sum(member.file_size for member in members) > MAX_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"That Excel workbook expands to more than {MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB, "
            "which is more than this app will import."
        )


def _open_workbook(data: bytes):
    """Open an .xlsx/.xlsm workbook from bytes with safe settings."""
    try:
        import openpyxl
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError(f"Excel import requires openpyxl. {_EXCEL_HELP}") from exc
    # openpyxl only uses its safe XML parser when defusedxml is installed.
    # Fail closed rather than parse untrusted XML without it.
    if not getattr(openpyxl, "DEFUSEDXML", False):
        raise RuntimeError(f"Excel import requires the defusedxml package for safe XML parsing. {_EXCEL_HELP}")
    _check_zip_container(data)
    try:
        return load_workbook(
            io.BytesIO(data),
            read_only=True,        # stream rows instead of loading the whole sheet
            data_only=True,        # cached values only; formulas are never evaluated
            keep_links=False,      # do not even parse external-workbook links
        )
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        raise ValueError("That file is not a valid Excel workbook.") from exc
    except Exception as exc:  # openpyxl raises assorted errors for malformed files
        raise ValueError(f"Could not read the Excel workbook: {exc}") from exc


def available_sheets(file_path: Path | str) -> list[str]:
    """Return worksheet names for Excel files, or a single CSV/TSV pseudo-sheet."""
    suffix = Path(file_path).suffix.lower()
    if suffix not in {".csv", ".tsv", ".xlsx", ".xlsm"}:
        raise ValueError(_UNSUPPORTED)
    _path, data = _read_file_bytes(file_path)
    if suffix in {".csv", ".tsv"}:
        return ["Data"]
    workbook = _open_workbook(data)
    try:
        return list(workbook.sheetnames)
    finally:
        workbook.close()


def _cell_text(value: object) -> str:
    return _clean_text(value)


def _clean_row(raw_row: Iterable[object]) -> list[str]:
    """Keep at most MAX_COLUMNS cells and drop trailing empty ones."""
    cells = [_cell_text(value) for value in islice(raw_row, MAX_COLUMNS)]
    while cells and not cells[-1]:
        cells.pop()
    return cells


def _collect_rows(raw_rows: Iterable[Iterable[object]]) -> list[list[str]]:
    """Turn raw rows into bounded lists of strings (see the MAX_* limits)."""
    rows: list[list[str]] = []
    blank_run = 0
    for raw_row in raw_rows:
        row = _clean_row(raw_row)
        if row:
            blank_run = 0
        else:
            blank_run += 1
            if blank_run > MAX_BLANK_ROW_RUN:
                break  # a huge formatted-but-empty area: nothing more to read
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise ValueError(f"That sheet has more than {MAX_ROWS:,} rows, which is more than this app will import.")
    while rows and not rows[-1]:
        rows.pop()
    return rows


def load_table(file_path: Path | str, sheet_name: Optional[str] = None) -> list[list[str]]:
    """Load a CSV, TSV, XLSX, or XLSM worksheet as rows of strings."""
    suffix = Path(file_path).suffix.lower()
    if suffix not in {".csv", ".tsv", ".xlsx", ".xlsm"}:
        raise ValueError(_UNSUPPORTED)
    _path, data = _read_file_bytes(file_path)

    if suffix in {".csv", ".tsv"}:
        text = None
        last_error = None
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError as exc:
                last_error = exc
        if text is None:
            raise ValueError(f"Could not decode the file as UTF-8 or Windows-1252: {last_error}")

        if suffix == ".tsv":
            delimiter = "\t"
        else:
            try:
                delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        try:
            return _collect_rows(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
        except csv.Error as exc:
            raise ValueError(f"That file is not valid CSV/TSV data: {exc}") from exc

    workbook = _open_workbook(data)
    try:
        selected_sheet = sheet_name or workbook.sheetnames[0]
        if selected_sheet not in workbook.sheetnames:
            raise ValueError(f'Worksheet "{selected_sheet}" was not found.')
        worksheet = workbook[selected_sheet]
        # max_col stops a spoofed sheet dimension from padding every row
        # out to thousands of columns.
        return _collect_rows(worksheet.iter_rows(max_col=MAX_COLUMNS, values_only=True))
    finally:
        workbook.close()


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
