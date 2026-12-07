"""Active liveness: a random pose challenge bound to a one-time nonce (docs/03 §3.4).

A printed photo or a replayed video cannot follow a random sequence it has never seen.
Checks per session (all O(1) per frame):
  1. a face in every frame;
  2. the same person in every frame (SFace ≥ 0.55);
  3. each frame's head pose matches the prompt (from YuNet landmarks);
  4. the poses actually differ (a static image cannot turn).
RBI's V-CIP FAQ says gestures are not mandatory, so failure leads to staff review, never to an
automatic rejection on liveness alone.
"""

from __future__ import annotations

import random
import secrets
from dataclasses import dataclass, field

from app.kyc.face import SAME_SESSION, Face, FaceEngine, NoFace

POSES = ("LEFT", "RIGHT", "UP", "DOWN")
YAW_TURN = 0.18        # |yaw| beyond this = clearly turned (measured frontal: -0.05…0.11; real turns ≈ 0.3–0.6)
PITCH_FRONTAL = (0.40, 0.75)


def new_challenge(rng: random.Random | None = None) -> tuple[str, list[str]]:
    r = rng or random.SystemRandom()
    first = r.choice(POSES)
    second = r.choice([p for p in POSES if p != first])
    return secrets.token_urlsafe(24), ["CENTER", first, second]


def pose_of(face: Face) -> str:
    """Classify a face as CENTER / LEFT / RIGHT / UP / DOWN from the landmarks.
    LEFT/RIGHT are from the person's point of view (front camera images are not mirrored here)."""
    yaw, pitch = face.yaw, face.pitch
    if yaw >= YAW_TURN:
        return "LEFT"
    if yaw <= -YAW_TURN:
        return "RIGHT"
    if pitch < PITCH_FRONTAL[0]:
        return "UP"
    if pitch > PITCH_FRONTAL[1]:
        return "DOWN"
    return "CENTER"


@dataclass
class LivenessResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    poses: list[str] = field(default_factory=list)
    identity_scores: list[float] = field(default_factory=list)
    reference: Face | None = None  # the frontal frame, used for face match

    def as_dict(self) -> dict:
        return {"passed": self.passed, "reasons": self.reasons, "poses": self.poses,
                "identity_scores": [round(s, 3) for s in self.identity_scores]}


def evaluate(engine: FaceEngine, frames: list[bytes], sequence: list[str]) -> LivenessResult:
    res = LivenessResult(False)
    if len(frames) != len(sequence):
        res.reasons.append(f"Expected {len(sequence)} photos, received {len(frames)}.")
        return res
    faces: list[Face] = []
    for i, f in enumerate(frames):
        try:
            faces.append(engine.analyse(f))
        except NoFace:
            res.reasons.append(f"No face found in photo {i + 1}.")
            return res
    res.poses = [pose_of(f) for f in faces]
    res.reference = faces[0]
    res.identity_scores = [engine.similarity(faces[0], f) for f in faces[1:]]
    if any(s < SAME_SESSION for s in res.identity_scores):
        res.reasons.append("The photos do not all show the same person.")
    wrong = [i + 1 for i, (want, got) in enumerate(zip(sequence, res.poses)) if want != got]
    if wrong:
        res.reasons.append("Head position did not follow the instructions in photo(s) " + ", ".join(map(str, wrong)) + ".")
    if len(set(res.poses)) < 2:
        res.reasons.append("The head did not move between photos.")
    res.passed = not res.reasons
    return res
