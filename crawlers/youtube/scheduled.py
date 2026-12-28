"""One search page per tick. Keep private snapshots out of public Actions logs."""
import os
import sys
import zlib
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from .crawl_youtube import PILOTS, discover, open_db


def main():
    cipher = Fernet(os.environ["YT_SNAPSHOT_KEY"])
    folder = Path("snapshot")
    folder.mkdir(exist_ok=True)
    restore = sys.argv[1:] == ["restore"]
    for pilot in PILOTS:
        path = folder / f"pilot_{pilot}.sqlite"
        sealed = path.with_suffix(".enc")
        if sealed.exists() or restore:
            with path.open("xb") as out:
                out.write(zlib.decompress(cipher.decrypt(sealed.read_bytes())))
        if restore:
            continue
        with closing(open_db(path)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Invalid snapshot")
            with db:
                cutoff = datetime.now(UTC) - timedelta(days=26)
                db.execute("DELETE FROM videos WHERE crawled_at < ?", (cutoff.isoformat(),))
            if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch" or (
                int(os.environ["GITHUB_RUN_NUMBER"]) - 1
            ) % len(PILOTS) == pilot - 1:
                with open(os.devnull, "w") as sink, redirect_stdout(sink):
                    discover(db, False, pilot, resume=True)
                print(f"Updated pilot {pilot}")
            count, candidates = db.execute("SELECT count(*), total(candidate) FROM videos").fetchone()
            print(f"Pilot {pilot}: {count} videos, {int(candidates)} candidates")
            db.execute("VACUUM")
        sealed.write_bytes(cipher.encrypt(zlib.compress(path.read_bytes())))


if __name__ == "__main__":
    main()
