"""Read an owner's continuation in the same OpenCode workspace, without sending a prompt."""

import sqlite3
from contextlib import closing
from pathlib import Path


def continuation(folder, state):
    if state["phase"] != "implementation" or not state.get("session"):
        return None
    database = Path.home() / ".local/share/opencode/opencode.db"
    if not database.exists():
        return None
    last = state["history"][-1]
    after = int((last["started"] + last["seconds"]) * 1000)
    sid = state["session"]
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT directory,time_busy,time_idle,idle_outcome FROM session_v2 "
                             "WHERE id=?", (sid,)).fetchone()
            if not row:
                return None
            directory, busy, idle, outcome = row
            if Path(directory).resolve() != (folder / "repo").resolve():
                raise ValueError("OpenCode session belongs to another checkout")
            user = db.execute("SELECT seq,time_created,json_extract(data,'$.text') FROM session_message "
                              "WHERE session_id=? AND type='user' AND time_created>? "
                              "ORDER BY seq DESC LIMIT 1", (sid, after)).fetchone()
            if busy and busy > (idle or 0):
                return {"busy": True}
            if not user:
                return None
            seq, started, decision = user
            if not idle or idle < started:
                return {"busy": True}
            text = ""
            if outcome == "succeeded":
                message = db.execute("SELECT id,json_extract(data,'$.finish') FROM session_message "
                                     "WHERE session_id=? AND type='assistant' AND seq>? "
                                     "ORDER BY seq DESC LIMIT 1", (sid, seq)).fetchone()
                if message and message[1] == "stop":
                    parts = db.execute("SELECT json_extract(data,'$.text') FROM session_part "
                                       "WHERE session_id=? AND message_id=? AND type='text' ORDER BY ordinal",
                                       (sid, message[0]))
                    text = "\n".join(part[0] for part in parts if part[0])
            return dict(busy=False, started=started/1000, seconds=(idle-started)/1000,
                        decision=decision or "", text=text)
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot confirm OpenCode session status: {exc}") from exc


def form(run, renew):
    """Offline decision draft. The owner still submits it from their own terminal."""
    command = f"./nightshift resolve {run}" + (" --renew" if renew else "")
    return f"""<h2>Owner decision</h2>
    <p>{"Authorize a new four-round cycle." if renew else "Clarify the blocker in the current round."}
    Draft your decision and copy the generated command into the nightshift terminal.
    This page does not submit anything.</p>
    <label for="decision">Decision</label>
    <textarea id="decision" rows="5" style="display:block;width:100%"></textarea>
    <pre id="command"></pre>
    <script>
    const field = document.getElementById('decision');
    field.oninput = () => {{
      const value = field.value.trim();
      const quoted = "'" + value.split("'").join("'\\"'\\"'") + "'";
      document.getElementById('command').textContent = value ? "{command} --decision " + quoted : "";
    }};
    </script>"""
