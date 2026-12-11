"""Who is in a photo that goes into the album.

OpenCV's two small models, on this machine: YuNet finds the faces, SFace turns each into 128 numbers that are close together for the same person.
Only somebody who did `/face learn`, or whom the owner added with `/face add`, is ever recognised; everybody else stays a face nobody knows, and nothing
about it is kept. A face belongs to a Discord id, or ("page-ann") to the page of somebody who isn't in the server.

Two halves that don't trust each other:
* `python -m foxbot.faces` opens the picture, which anybody may have sent: a process of its own without an environment, on Linux in bubblewrap without
  network. It reads one picture on stdin and writes the numbers of its faces to stdout. It never sees whose faces are known.
* `Faces`, in the bot, compares those numbers. What it knows is a file per person in state/faces/, which only the bot can open: never in a git repo, the
  database, or a log. The photos themselves aren't kept."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

log = logging.getLogger("foxbot.faces")
MODELS = Path("/opt/foxbot-models")        # deploy/install.sh puts them there and checks them
FIND, COMPARE = "face_detection_yunet_2026may.onnx", "face_recognition_sface_2021dec.onnx"
SHA256 = {FIND: "ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0",
          COMPARE: "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"}
KIND = SHA256[COMPARE][:12]                 # numbers from another model mean nothing to this one
APP = Path(__file__).resolve().parent.parent
MAX_SIDE = 1600                             # a picture is made this small first
MAX_FACES = 30
TIME_S = 10                                 # then the picture is saved without names
SAME, AHEAD = 0.50, 0.10                    # how alike (1 is identical), and how far ahead of the next person. OpenCV's own line is 0.363. Not for relatives: at 0.50 fathers,
                                            # sons and brothers may get each other's names, at 0.65 nobody did, but that missed 4 of 7 photos of one test group
TAKEN = 0.55                                # a face this much like somebody's who is known can't be learned as somebody else's
ALIKE = 0.45                                # a person's own photos among themselves
BIG, SURE = 48, 0.85                        # pixels across and how certain YuNet is, for a face that may get a name
PHOTOS = (3, 10)                            # as many as Discord takes in one go


class FaceProblem(Exception):
    """Said to the person: why it didn't work. `unused`: which photos were no use, and why."""

    def __init__(self, text: str = "", unused: dict[int, str] | None = None):
        super().__init__(text)
        self.unused = unused or {}


class Unlearned(FaceProblem):
    """They had their face unlearned themselves: nobody but them turns it on again."""


class TooAlike(FaceProblem):
    """Somebody who is known already has that face, or nearly."""


@dataclass(frozen=True)
class Face:
    numbers: tuple[float, ...]
    size: int
    sure: float
    x: float = 0            # where in the picture its middle is, from the left

    @property
    def good(self) -> bool:
        return self.size >= BIG and self.sure >= SURE


@dataclass(frozen=True)
class Seen:
    """What a picture shows: the Discord ids of the people it knows, and how many faces there are."""
    people: tuple[str, ...] = ()
    faces: int = 0
    turns: tuple[int, ...] = ()         # for Faces.still: which learning of each person's face this is from
    row: tuple[str, ...] = field(default=(), compare=False)         # every face from left to right: whose, or "" for one it doesn't know


def unit(v) -> tuple[float, ...]:
    n = math.sqrt(sum(x * x for x in v))
    if len(v) != 128 or not math.isfinite(n) or n == 0:
        raise ValueError("not a face's numbers")
    return tuple(x / n for x in v)


def alike(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def middle(vs) -> tuple[float, ...]:
    return unit([sum(x) for x in zip(*vs)])


class Faces:
    def __init__(self, state_dir: Path, models: Path = MODELS, unlearned=lambda user_id: False):
        """`unlearned(id)`: did they say they don't want this? Every way in asks it here (`learn`, `move`), so none of them has to remember to."""
        self.unlearned = unlearned
        self.state_dir, self.models, self.dir = state_dir, models, state_dir / "state" / "faces"
        self._one = asyncio.Semaphore(1)            # one at a time: it is heavy on a small server
        self._turn: Counter[str] = Counter()        # goes up whenever somebody's face is learned or forgotten

    # ---------------------------------------------------------------- who is known
    def _file(self, user_id: str) -> Path:
        if not re.fullmatch(r"\d{5,25}|page-[a-z0-9][a-z0-9._-]{0,39}", user_id):
            raise ValueError("not a Discord id or a page")
        return self.dir / f"{user_id}.json"

    def known(self) -> dict[str, tuple[float, ...]]:
        out = {}
        for f in self.dir.glob("*.json"):
            try:
                d = json.loads(f.read_text())
                if d["kind"] == KIND:
                    out[f.stem] = unit(d["numbers"])
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("a face file can't be read; that person has to do /face learn again")
        return out

    def stamps(self) -> dict[str, int]:
        """Who is enrolled, and since when: learned again is another stamp, and the album is gone over once more."""
        out = {}
        for who in self.known():
            try:
                out[who] = self._file(who).stat().st_mtime_ns
            except FileNotFoundError:
                pass
        return out

    def knows(self, user_id: str) -> bool:
        return user_id in self.known()

    def forget(self, user_id: str) -> bool:
        """Gone at once, whatever state the file is in. What is being learned or looked at right now notices (`still`)."""
        self._turn[user_id] += 1
        try:
            self._file(user_id).unlink()
            return True
        except FileNotFoundError:
            return False

    @staticmethod
    def clear_ones(photos: list[bytes], seen: list[list[Face] | None], most: int = PHOTOS[1]) -> tuple[tuple[float, ...], dict[int, str]]:
        """For learning, from photos as people have them: the numbers of the person the usable ones show, and which were no use and why. A small face in
        the background is somebody passing by. `seen`: None for one that didn't open."""
        if (n := len({hashlib.sha256(p).digest() for p in photos})) < PHOTOS[0]:
            raise FaceProblem(f"I need at least {PHOTOS[0]} different photos.")
        if n > most:
            raise FaceProblem(f"That's too many different photos, {most} at most.")
        got, out = {}, {}
        for i, faces in enumerate(seen, 1):
            big = sorted(faces or [], key=lambda f: -f.size)
            if alone([f.size for f in big]):
                big = big[:1]
            why = "I couldn't open it" if faces is None else "no face I can find" if not big else "more than one face" if len(big) > 1 else \
                "the face is too small, blurry or turned away" if not big[0].good else ""
            if why:
                out[i] = why
            else:
                got[i] = big[0].numbers
        if len(got) < 2:
            raise FaceProblem(f"I couldn't use {'; '.join(f'photo {i}: {why}' for i, why in out.items())}. I need at least 2 clear ones, close and from the front.", out)
        # whoever more than half of the usable ones show: everybody who looks like the one that has the most others like it, and then like all of them together
        group = max(([i for i in got if alike(got[i], got[one]) >= ALIKE - 0.1] for one in got), key=len)
        me = middle([got[i] for i in group])
        group = [i for i in group if alike(got[i], me) >= ALIKE]
        if len(group) < max(2, len(got) // 2 + 1):
            raise FaceProblem("Those photos don't look like the same person to me. Try clearer ones.", out)
        out.update({i: "it doesn't look like the same person" for i in got if i not in group})
        return middle([got[i] for i in group]), dict(sorted(out.items()))

    def before(self, user_id: str) -> bytes | None:
        """What is known now, for `put_back`."""
        try:
            return self._file(user_id).read_bytes()
        except FileNotFoundError:
            return None

    def put_back(self, user_id: str, was: bytes | None) -> None:
        """"Undo" after somebody was added: as it was before, unless they have unlearned themselves since."""
        if was is None or self.unlearned(user_id):
            self.forget(user_id)
        else:
            self._write(user_id, was)

    def _write(self, user_id: str, data: bytes) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".new")         # 0600 from the start
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, self._file(user_id))
            self._turn[user_id] += 1
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def move(self, old: str, new: str) -> None:
        """Two pages became one, or somebody with a page joined the server. What `new` has already stays. Somebody who unlearned themselves
        doesn't come back this way: then it's only deleted."""
        if old != new and self._file(old).is_file():
            if not self._file(new).exists() and not self.unlearned(new):
                os.replace(self._file(old), self._file(new))
            self.forget(old)
            self._turn[new] += 1

    async def learn(self, user_id: str, photos: list[bytes], same: tuple[str, ...] = (), own: bool = False, most: int = PHOTOS[1]) -> dict[int, str]:
        """From photos that show this person. Returns which of them were no use and why. What was known about them before is replaced, also under `same`, their other keys. `own`: they did it themselves."""
        if not own and self.unlearned(user_id):
            raise Unlearned("They had me unlearn their face.")
        turn, seen = self._turn[user_id], []
        for p in photos:
            try:
                seen.append(await self.find(p))
            except Exception as e:
                log.warning("learning a face: %s", type(e).__name__)
                seen.append(None)
        me, unused = self.clear_ones(photos, seen, most)
        if any(alike(me, v) >= TAKEN for uid, v in self.known().items() if uid not in (user_id, *same)):
            raise TooAlike("This can't be added. Ask the owner.")         # no more than that, or the command tells who is in a photo
        if self._turn[user_id] != turn or not own and self.unlearned(user_id):
            raise FaceProblem("That face was unlearned while I was still learning it, so I stopped.")
        self._write(user_id, json.dumps({"kind": KIND, "numbers": [round(x, 6) for x in me]}).encode())
        for other in same:
            self.forget(other)
        return unused

    # ---------------------------------------------------------------- one picture
    async def who(self, data: bytes) -> Seen:
        """Never raises and never takes long: without an answer the picture is saved as it always was."""
        known, t, turn = self.known(), time.monotonic(), self._turn.copy()
        if not known:
            return Seen()
        try:
            faces = await self.find(data)
        except Exception as e:
            log.warning("looking for faces: %s: %s", type(e).__name__, str(e)[:200])
            return Seen()
        log.info("looked for faces in %.1f s", time.monotonic() - t)
        seen = match(known, faces)
        seen = replace(seen, turns=tuple(turn[uid] for uid in seen.people))
        people = self.still(seen)                   # somebody may have had theirs forgotten while the picture was looked at
        return replace(seen, people=people, turns=tuple(turn[uid] for uid in people))

    def still(self, seen: Seen) -> tuple[str, ...]:
        """Asked right before the names are written, and once more after: without whoever had their face forgotten since the picture was looked at."""
        return tuple(uid for uid, turn in zip(seen.people, seen.turns) if self._turn[uid] == turn and self._file(uid).is_file())

    async def find(self, data: bytes) -> list[Face]:
        return [Face(unit(f["numbers"]), int(f["size"]), float(f["sure"]), float(f.get("x", 0))) for f in json.loads(await self.run(data))[:MAX_FACES]]

    async def small(self, data: bytes) -> bytes:
        """A photo for keeping: upright, not huge, and without what the camera wrote into it, like where it was taken."""
        out = await self.run(data, "--small")
        if not out.startswith(b"\xff\xd8\xff"):
            raise ValueError("not a JPEG")
        return out

    async def run(self, data: bytes, *more: str) -> bytes:
        async with asyncio.timeout(3 * TIME_S):             # with the wait for its turn
            async with self._one:
                return await self._run(data, *more)

    async def _run(self, data: bytes, *more: str) -> bytes:
        from . import bwrap
        from .procs import spawn
        argv, cwd, scratch = [sys.executable, "-m", "foxbot.faces", str(self.models), *more], APP, None
        if sys.platform.startswith("linux"):
            venv = Path(sys.prefix)
            box = bwrap.profile(Path.home(), self.state_dir, (), (APP, venv, self.models))
            if why := await asyncio.to_thread(bwrap.problem, box):
                raise RuntimeError(why)
            box.scratch_root.mkdir(parents=True, exist_ok=True)
            scratch = Path(tempfile.mkdtemp(prefix="faces-", dir=box.scratch_root))
            argv, cwd = box.argv(argv, APP, scratch), Path("/")
        p = None
        try:
            p = await spawn(*argv, cwd=str(cwd), env={"PATH": "/usr/bin:/bin"}, start_new_session=True,
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(p.communicate(data), TIME_S)
            if p.returncode != 0:
                raise RuntimeError(f"exit {p.returncode}: {(err.decode(errors='replace').strip().splitlines() or [''])[-1][-200:]}")
            return out
        finally:
            if p is not None and p.returncode is None:
                p.kill()
                await p.wait()
            if scratch:
                await asyncio.to_thread(shutil.rmtree, scratch, True)


def alone(sizes: list[int]) -> bool:
    """Is a picture of one person, given its faces' sizes, biggest first? Somebody small in the background doesn't count."""
    return len(sizes) == 1 or len(sizes) > 1 and sizes[1] * 2 <= sizes[0]


def match(known: dict[str, tuple[float, ...]], faces: list[Face]) -> Seen:
    """A wrong name is worse than none: it has to be a good look, clearly alike, and clearly more alike than anybody else who is known."""
    people, row = [], []
    for f in sorted(faces, key=lambda f: f.x):
        row.append("")
        best = sorted(((alike(f.numbers, v), uid) for uid, v in known.items()), reverse=True)
        if f.good and best and best[0][0] >= SAME and (len(best) < 2 or best[0][0] - best[1][0] >= AHEAD):
            people.append(best[0][1])
            row[-1] = best[0][1]
    return Seen(tuple(dict.fromkeys(people)), len(faces), row=tuple(row))


# ------------------------------------------------------------------------------------------------ the process that opens the picture
def upright(data: bytes):
    """The picture, small enough, the right way up. Phones save photos lying on their side with a note about it."""
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 50_000_000
    im = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP"))
    if im.width * im.height > Image.MAX_IMAGE_PIXELS:
        raise ValueError("too many pixels")
    im.seek(0)
    im.draft("RGB", (MAX_SIDE, MAX_SIDE))           # a big JPEG is read smaller, which is much quicker
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    return im


def look(data: bytes, models: Path) -> list[dict]:
    import cv2
    import numpy as np
    cv2.setNumThreads(2)
    im = upright(data)
    bgr = np.ascontiguousarray(np.asarray(im)[:, :, ::-1])
    _, rows = cv2.FaceDetectorYN.create(str(models / FIND), "", (im.width, im.height), 0.7, 0.3, 200).detect(bgr)
    rows = sorted([] if rows is None else list(rows), key=lambda r: -r[2] * r[3])[:MAX_FACES]
    sface = cv2.FaceRecognizerSF.create(str(models / COMPARE), "") if rows else None
    return [{"size": int(min(r[2], r[3])), "sure": round(float(r[14]), 3), "x": int(r[0] + r[2] / 2),
             "numbers": [float(x) for x in sface.feature(sface.alignCrop(bgr, r)).flatten()]} for r in rows]


def check(models: Path) -> str:
    """For the doctor and the installer: is everything there, and does it run?"""
    for name, want in SHA256.items():
        f = models / name
        if not f.is_file():
            return f"{f} is missing"
        if hashlib.sha256(f.read_bytes()).hexdigest() != want:
            return f"{f} isn't the file it should be"
    from PIL import Image
    import cv2
    import numpy as np
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), "gray").save(buf, "PNG")
    look(buf.getvalue(), models)
    n = cv2.FaceRecognizerSF.create(str(models / COMPARE), "").feature(np.zeros((112, 112, 3), np.uint8)).size
    if n != 128:
        return f"the model gives {n} numbers"
    from .mog import MESH, MESH_SHA256
    f = models / MESH
    return "" if f.is_file() and hashlib.sha256(f.read_bytes()).hexdigest() == MESH_SHA256 else f"names work, but not /mog versus: {f} is missing or isn't the file it should be"


def main() -> int:
    import resource
    models = Path(sys.argv[1])
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
    if "--check" in sys.argv:
        why = check(models)
        print(why or "ok", file=sys.stderr if why else sys.stdout)
        return bool(why)
    data = sys.stdin.buffer.read(20_000_000)
    if "--small" in sys.argv:           # for keeping it (Faces.small)
        buf = io.BytesIO()
        upright(data).save(buf, "JPEG", quality=90, exif=b"")
        sys.stdout.buffer.write(buf.getvalue())
    elif "--measure" in sys.argv:       # for /mog
        from .mog import measure
        sys.stdout.write(json.dumps(measure(data, models)))
    else:
        sys.stdout.write(json.dumps(look(data, models)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
