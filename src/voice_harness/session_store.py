"""Host-owned SQLite storage for sessions, profile snapshots and completed turns."""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import json
import sqlite3
from time import time
from uuid import uuid4

from .contracts import Message, VoiceError
from .session_profiles import DEFAULT_KINDROID, ModelProfile, SessionConfig, profile_name


def encode(values):
    return json.dumps(values, ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    config: SessionConfig
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class PromptProfile:
    name: str
    model_id: str
    prompt: str


class SessionStore:
    def __init__(self, directory, legacy=None, *, unresolved=()):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "sessions.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._initialize(db, *(legacy() if legacy is not None else ({}, None)))
                version = 1
            if version == 1:
                db.execute("ALTER TABLE turn ADD COLUMN delivery_confirmed INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE turn ADD COLUMN destination_ref TEXT")
                db.execute("UPDATE turn SET delivery_confirmed = 1"
                           " WHERE status = 'complete' AND json_extract(config, '$.model.provider') <> 'local'")
                db.execute("CREATE TABLE phone_submission (login TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES session,"
                           " request_id TEXT NOT NULL, turn_id TEXT NOT NULL UNIQUE REFERENCES turn(id),"
                           " PRIMARY KEY(login, session_id, request_id))")
                db.execute("PRAGMA user_version = 2")
                version = 2
            if version == 2:
                db.execute("ALTER TABLE turn ADD COLUMN transcript_time INTEGER NOT NULL DEFAULT 0")
                # The prior schema recorded only the last session update, so
                # place the legacy turns together and retain their sequence order.
                db.execute("UPDATE turn SET transcript_time = (SELECT CAST(updated * 1000 AS INTEGER) FROM session"
                           " WHERE session.id = turn.session_id)")
                db.execute("CREATE INDEX session_transcript_time ON turn(session_id, transcript_time, seq)")
                db.execute("CREATE TABLE kindroid_history (seq INTEGER PRIMARY KEY,"
                           " session_id TEXT NOT NULL REFERENCES session, destination TEXT NOT NULL,"
                           " provider_id TEXT NOT NULL, timestamp INTEGER NOT NULL, speaker TEXT NOT NULL,"
                           " source TEXT NOT NULL, body TEXT NOT NULL, local_id TEXT,"
                           " UNIQUE(session_id, destination, provider_id), UNIQUE(session_id, local_id))")
                db.execute("CREATE INDEX kindroid_transcript_time ON kindroid_history(session_id, timestamp, seq)"
                           " WHERE local_id IS NULL")
                db.execute("CREATE TABLE kindroid_history_cursor (session_id TEXT NOT NULL REFERENCES session,"
                           " destination TEXT NOT NULL, timestamp INTEGER NOT NULL, PRIMARY KEY(session_id, destination))")
                db.execute("PRAGMA user_version = 3")
            elif version != 3:
                raise VoiceError("The session database requires a different version of Voice Harness.")
            db.execute("UPDATE turn SET status = 'interrupted' WHERE status = 'pending'")
            db.executemany("UPDATE turn SET status = 'uncertain' WHERE id = ? AND status IN ('interrupted', 'uncertain')"
                           " AND delivery_confirmed = 0",
                           ((ident,) for ident in unresolved))
            db.execute("UPDATE turn SET status = 'interrupted' WHERE status = 'uncertain' AND id NOT IN"
                       " (SELECT value FROM json_each(?))", (encode(unresolved),))

    @staticmethod
    def _initialize(db, legacy_profiles, legacy_active):
        for statement in (
            "CREATE TABLE model_profile (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL, data TEXT NOT NULL)",
            "CREATE TABLE prompt_profile (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL,"
            " model_id TEXT NOT NULL REFERENCES model_profile, prompt TEXT NOT NULL)",
            "CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT NOT NULL, config TEXT NOT NULL,"
            " created REAL NOT NULL, updated REAL NOT NULL)",
            "CREATE TABLE turn (seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, session_id TEXT NOT NULL REFERENCES session,"
            " input_mode TEXT NOT NULL, text TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL,"
            " reply_id TEXT, speaker TEXT, reply TEXT)",
            "CREATE INDEX session_turn ON turn(session_id, seq)",
            "CREATE UNIQUE INDEX session_pending ON turn(session_id) WHERE status = 'pending'",
            "CREATE TABLE selection (slot INTEGER PRIMARY KEY CHECK (slot = 1), session_id TEXT NOT NULL REFERENCES session)",
            "CREATE TABLE provider_binding (session_id TEXT NOT NULL REFERENCES session, profile_key TEXT NOT NULL,"
            " reference TEXT NOT NULL, PRIMARY KEY (session_id, profile_key))",
        ):
            db.execute(statement)
        kindroid_id = uuid4().hex
        SessionStore._save_model(db, kindroid_id, DEFAULT_KINDROID)
        selected = SessionConfig(DEFAULT_KINDROID, model_id=kindroid_id)
        for old in legacy_profiles.values():
            model = ModelProfile.with_api(old)
            ident = uuid4().hex
            SessionStore._save_model(db, ident, model)
            prompt_id = None
            if old.system_prompt.strip():
                prompt_id = uuid4().hex
                SessionStore._save_prompt(db, prompt_id, PromptProfile(old.name, ident, old.system_prompt))
            if legacy_active == old.name:
                selected = SessionConfig(model, old.system_prompt, old.name if prompt_id else "", ident, prompt_id)
        SessionStore._insert_session(db, "Conversation", selected)
        db.execute("PRAGMA user_version = 1")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    @staticmethod
    def _save_model(db, ident, profile):
        db.execute("INSERT INTO model_profile VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET"
                   " name=excluded.name, name_key=excluded.name_key, data=excluded.data",
                   (ident, profile.name, profile.name.casefold(), encode(asdict(profile))))

    @staticmethod
    def _save_prompt(db, ident, profile):
        db.execute("INSERT INTO prompt_profile VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET"
                   " name=excluded.name, name_key=excluded.name_key, model_id=excluded.model_id, prompt=excluded.prompt",
                   (ident, profile.name, profile.name.casefold(), profile.model_id, profile.prompt))

    def models(self, *, limit=-1, offset=0):
        with self.connect() as db:
            return {row["id"]: ModelProfile(**json.loads(row["data"]))
                    for row in db.execute("SELECT * FROM model_profile ORDER BY name_key LIMIT ? OFFSET ?", (limit, offset))}

    def prompts(self, *, limit=-1, offset=0):
        with self.connect() as db:
            return {row["id"]: PromptProfile(row["name"], row["model_id"], row["prompt"])
                    for row in db.execute("SELECT * FROM prompt_profile ORDER BY name_key LIMIT ? OFFSET ?", (limit, offset))}

    def summaries(self, *, limit, offset=0):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, title FROM session ORDER BY updated DESC, id LIMIT ? OFFSET ?", (limit, offset))]

    def save_model(self, profile, editing=None):
        ident = editing or uuid4().hex
        try:
            with self.connect() as db:
                if editing:
                    before = self._model(db, ident)
                    if before.provider != profile.provider:
                        raise VoiceError("Create a new profile to use a different provider.")
                self._save_model(db, ident, profile)
        except sqlite3.IntegrityError:
            raise VoiceError("That model profile name is already in use.") from None
        return ident

    def save_prompt(self, profile, editing=None):
        profile_name(profile.name)
        ident = editing or uuid4().hex
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self._config(db, profile)
                self._save_prompt(db, ident, profile)
        except sqlite3.IntegrityError:
            raise VoiceError("That prompt profile name is already in use.") from None
        return ident

    @staticmethod
    def _model(db, ident):
        row = db.execute("SELECT data FROM model_profile WHERE id = ?", (ident,)).fetchone()
        if row is None:
            raise VoiceError("Choose a saved model profile.")
        return ModelProfile(**json.loads(row[0]))

    def _config(self, db, profile, prompt_id=None):
        return SessionConfig(self._model(db, profile.model_id), profile.prompt, profile.name, profile.model_id, prompt_id)

    def _resolve(self, db, model_id, prompt_id):
        if bool(model_id) == bool(prompt_id):
            raise VoiceError("Choose one model profile or prompt profile.")
        if model_id:
            return SessionConfig(self._model(db, model_id), model_id=model_id)
        row = db.execute("SELECT name, model_id, prompt FROM prompt_profile WHERE id = ?", (prompt_id,)).fetchone()
        if row is None:
            raise VoiceError("Choose a saved prompt profile.")
        return self._config(db, PromptProfile(*row), prompt_id)

    @staticmethod
    def _insert_session(db, title, config):
        now = time()
        session = Session(uuid4().hex, title, config, now, now)
        db.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)", (session.id, title, encode(config.encode()), now, now))
        db.execute("INSERT OR REPLACE INTO selection VALUES (1, ?)", (session.id,))
        return session

    def create(self, title, *, model_id=None, prompt_id=None):
        profile_name(title)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._insert_session(db, title, self._resolve(db, model_id, prompt_id))

    @staticmethod
    def _session(row):
        return Session(row["id"], row["title"], SessionConfig.decode(json.loads(row["config"])),
                       row["created"], row["updated"])

    def list(self, *, limit=100, offset=0):
        with self.connect() as db:
            return tuple(self._session(row) for row in db.execute(
                "SELECT * FROM session ORDER BY updated DESC, id LIMIT ? OFFSET ?", (limit, offset)))

    def get(self, ident=None):
        with self.connect() as db:
            row = (db.execute("SELECT * FROM session WHERE id = ?", (ident,)).fetchone() if ident is not None else
                   db.execute("SELECT session.* FROM session JOIN selection ON session.id = selection.session_id").fetchone())
            if row is None:
                raise VoiceError("Choose a saved session.")
            return self._session(row)

    def select(self, ident):
        session = self.get(ident)
        with self.connect() as db:
            db.execute("UPDATE selection SET session_id = ? WHERE slot = 1", (ident,))
        return session

    def switch(self, ident, *, model_id=None, prompt_id=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT title, created FROM session WHERE id = ?", (ident,)).fetchone()
            if row is None:
                raise VoiceError("Choose a saved session.")
            if db.execute("SELECT 1 FROM turn WHERE session_id = ? AND status = 'pending'", (ident,)).fetchone():
                raise VoiceError("Wait for the session turn to finish.")
            config = self._resolve(db, model_id, prompt_id)
            now = time()
            db.execute("UPDATE session SET config = ?, updated = ? WHERE id = ?", (encode(config.encode()), now, ident))
            return Session(ident, row["title"], config, row["created"], now)

    def begin(self, session, ident, text, mode, *, submission=None):
        with self.connect() as db:
            now = time()
            db.execute("INSERT INTO turn (id, session_id, input_mode, text, config, status, transcript_time)"
                       " VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                       (ident, session.id, mode, text, encode(session.config.encode()), int(now * 1000)))
            db.execute("UPDATE session SET updated = ? WHERE id = ?", (now, session.id))
            if submission is not None:
                login, request_id = submission
                db.execute("INSERT INTO phone_submission VALUES (?, ?, ?, ?)", (login, session.id, request_id, ident))

    def phone_submission(self, login, session_id, request_id):
        with self.connect() as db:
            return db.execute(
                "SELECT turn.id, turn.text, turn.status, turn.delivery_confirmed FROM phone_submission"
                " JOIN turn ON turn.id = phone_submission.turn_id"
                " WHERE login = ? AND phone_submission.session_id = ? AND request_id = ?",
                (login, session_id, request_id)).fetchone()

    def delivery_destination(self, ident, reference):
        with self.connect() as db:
            db.execute("UPDATE turn SET destination_ref = ? WHERE id = ? AND status = 'pending'", (reference, ident))

    def confirm_delivery(self, ident):
        with self.connect() as db:
            changed = db.execute("UPDATE turn SET delivery_confirmed = 1 WHERE id = ? AND status = 'pending'",
                                 (ident,)).rowcount
            if changed != 1:
                raise VoiceError("Could not record provider delivery for the current turn.")

    def settled_deliveries(self, ids):
        with self.connect() as db:
            return tuple(row[0] for row in db.execute(
                "SELECT id FROM turn WHERE (delivery_confirmed = 1 OR status = 'checked')"
                " AND id IN (SELECT value FROM json_each(?))",
                (encode(ids),)))

    def bind_provider(self, ident, key, reference):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO provider_binding VALUES (?, ?, ?)", (ident, key, reference))
            current = db.execute("SELECT reference FROM provider_binding WHERE session_id = ? AND profile_key = ?",
                                 (ident, key)).fetchone()[0]
            if current != reference:
                raise VoiceError("The configured Kindroid identity changed. Choose a different profile or start a new session.")

    def settle(self, ident, status, reply=None):
        with self.connect() as db:
            db.execute("UPDATE turn SET status = ?, reply_id = ?, speaker = ?, reply = ?"
                       " WHERE id = ? AND status = 'pending'",
                       (status, reply.id if reply else None, reply.speaker if reply else None,
                        reply.body if reply else None, ident))

    def history(self, ident):
        with self.connect() as db:
            rows = db.execute("SELECT text, reply FROM turn WHERE session_id = ? AND status = 'complete'"
                              " ORDER BY seq DESC LIMIT 8", (ident,)).fetchall()
        return tuple((row["text"], row["reply"]) for row in reversed(rows))

    def kindroid_history_cursor(self, ident, destination):
        with self.connect() as db:
            row = db.execute("SELECT timestamp FROM kindroid_history_cursor WHERE session_id = ? AND destination = ?",
                             (ident, destination)).fetchone()
        return row[0] if row is not None else None

    def save_kindroid_history(self, session, destination, page):
        added = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            candidates = {}
            for turn in db.execute(
                "SELECT id, text, reply_id, reply, transcript_time FROM turn WHERE session_id = ?"
                " AND delivery_confirmed = 1 AND (destination_ref = ? OR"
                " (destination_ref IS NULL AND config = ?)) ORDER BY seq DESC LIMIT 100",
                (session.id, destination, encode(session.config.encode())),
            ):
                candidates.setdefault(("Marc", turn["text"].strip()), []).append((turn["id"], turn["transcript_time"]))
                if turn["reply_id"] and turn["reply"]:
                    candidates.setdefault(("Hannah", turn["reply"].strip()), []).append(
                        (turn["reply_id"], turn["transcript_time"]))
            matched = {row[0] for row in db.execute(
                "SELECT local_id FROM kindroid_history WHERE session_id = ? AND local_id IS NOT NULL", (session.id,))}
            for message in page.messages:
                local_id = None
                if message.source in ("API", "?"):
                    matches = candidates.get((message.speaker, message.body.strip()), ())
                    nearby = ((abs(timestamp - message.timestamp), ident) for ident, timestamp in matches
                              if ident not in matched and abs(timestamp - message.timestamp) <= 300_000)
                    _, local_id = min(nearby, key=lambda match: match[0], default=(None, None))
                inserted = db.execute(
                    "INSERT INTO kindroid_history"
                    " (session_id, destination, provider_id, timestamp, speaker, source, body, local_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id, destination, provider_id) DO NOTHING",
                    (session.id, destination, message.id, message.timestamp, message.speaker, message.source,
                     message.body, local_id)).rowcount
                if inserted:
                    if local_id is None:
                        added += 1
                    else:
                        matched.add(local_id)
            db.execute("INSERT INTO kindroid_history_cursor VALUES (?, ?, ?)"
                       " ON CONFLICT(session_id, destination) DO UPDATE"
                       " SET timestamp = MAX(timestamp, excluded.timestamp)", (session.id, destination, page.through))
        return added

    def transcript(self, ident, *, limit=100, before=None):
        with self.connect() as db:
            return self._transcript(db, ident, limit, before)

    def transcript_page(self, ident, *, limit, before):
        with self.connect() as db:
            db.execute("BEGIN")
            messages, previous = self._transcript(db, ident, limit, before)
            reply = self._latest_reply(db, ident)
        return messages, previous, reply["reply_id"] if reply else None, bool(reply and reply["reply"])

    @staticmethod
    def _transcript(db, ident, limit, before):
        boundary = None
        if before is not None:
            if before > 0:
                boundary = db.execute("SELECT transcript_time FROM turn WHERE session_id = ? AND seq = ?",
                                      (ident, before)).fetchone()
            else:
                boundary = db.execute("SELECT timestamp FROM kindroid_history WHERE session_id = ? AND seq = ?",
                                      (ident, -before)).fetchone()
            if boundary is None:
                return (), None
        # Local and imported rows have independent sequences. The cursor's sign
        # identifies the source while preserving the original positive turn cursors.
        cutoff = (before, boundary[0] if boundary else 0, abs(before or 0), before)
        rows = db.execute(
            "WITH local_page AS (SELECT current.seq AS cursor, current.seq AS position,"
            " current.transcript_time, current.id, current.text,"
            " current.config, current.status, current.input_mode, current.reply_id, current.speaker, current.reply,"
            " current.delivery_confirmed, NULL AS source, (SELECT previous.config FROM turn AS previous"
            " WHERE previous.session_id = current.session_id AND previous.seq < current.seq"
            " ORDER BY previous.seq DESC LIMIT 1) AS previous_config FROM turn AS current"
            " WHERE session_id = ? AND (? IS NULL OR (transcript_time, seq, seq) < (?, ?, ?))"
            " ORDER BY transcript_time DESC, seq DESC LIMIT ?),"
            " imported_page AS (SELECT -seq, seq, timestamp, 'kindroid-history-' || seq, body,"
            " NULL, NULL, NULL, NULL, speaker, NULL, 0, source, NULL FROM kindroid_history"
            " WHERE session_id = ? AND local_id IS NULL AND (? IS NULL OR (timestamp, seq, -seq) < (?, ?, ?))"
            " ORDER BY timestamp DESC, seq DESC LIMIT ?)"
            " SELECT * FROM local_page UNION ALL SELECT * FROM imported_page"
            " ORDER BY transcript_time DESC, position DESC, cursor DESC LIMIT ?",
            (ident, *cutoff, limit + 1, ident, *cutoff, limit + 1, limit + 1)).fetchall()
        turns = []
        for row in reversed(rows[:limit]):
            if row["source"] is not None:
                origin = {"API": "Kindroid API", "TK": "Kindroid text", "VK": "Kindroid voice"}.get(
                    row["source"], "Kindroid")
                turns.append(Message(row["id"], row["speaker"], row["text"], origin=origin))
                continue
            mode = "Voice" if row["input_mode"] == "voice" else "Typed"
            status = {"complete": "", "pending": "Sending", "uncertain": "Delivery unconfirmed", "checked": "Delivery checked",
                      "not_sent": "Not sent", "interrupted": "Interrupted", "failed": "Reply incomplete"}.get(row["status"], "")
            if row["delivery_confirmed"] and row["status"] != "complete":
                status = {"pending": "Sent", "interrupted": "Sent · reply interrupted",
                          "failed": "Sent · reply incomplete"}.get(row["status"], status)
            label = SessionConfig.decode(json.loads(row["config"])).label
            if row["previous_config"] is not None and row["previous_config"] != row["config"]:
                label = f"Profile changed to {label}"
            turns.append(Message(row["id"], "Marc", row["text"], " · ".join(filter(None, (mode, label, status)))))
            if row["reply_id"]:
                turns.append(Message(row["reply_id"], row["speaker"], row["reply"]))
        return tuple(turns), rows[limit - 1]["cursor"] if len(rows) > limit else None

    @staticmethod
    def _latest_reply(db, ident):
        return db.execute("SELECT reply_id, reply FROM turn WHERE session_id = ? AND reply IS NOT NULL"
                          " ORDER BY seq DESC LIMIT 1", (ident,)).fetchone()

    def latest_reply(self, ident):
        with self.connect() as db:
            row = self._latest_reply(db, ident)
        return row["reply"] if row else ""

    def latest_reply_id(self, ident):
        with self.connect() as db:
            row = self._latest_reply(db, ident)
        return row["reply_id"] if row else None

    def resolve_delivery(self, ident):
        with self.connect() as db:
            db.execute("UPDATE turn SET status = 'checked' WHERE id = ? AND status = 'uncertain'", (ident,))
