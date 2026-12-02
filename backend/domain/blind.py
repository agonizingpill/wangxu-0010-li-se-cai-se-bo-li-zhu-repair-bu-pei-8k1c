"""Two-person blind color readings for reservations whose snapshot upper
bound crosses the acceptance line or cannot be computed.

Rules enforced here:

* The lane is decided from the reservation's frozen upper bound.
* Each account contributes at most one reading per reservation and the two
  readers must be distinct (database unique constraint + row lock).
* Before both readings are in, a reader can only see their own reading; the
  other reading stays sealed.  Once the pair is complete both are visible.
* A retried submission (same reader, or same idempotency key) replays the
  stored reading and never inserts another reading or handover archive.
* The handover archive is issued in the same transaction as the second
  reading only when both measured ΔE₇₆ values are within the line.  An
  over-line reading is retained in the review queue and the reservation is
  parked in ``review``.
"""
from fastapi import APIRouter, Depends, Query, Request
from psycopg.types.json import Jsonb

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.color_bound import HANDOVER_COLOR_DELTA, blind_required, lane_for_lock
from domain.contracts import BlindReadingIn, LockState
from domain.intake import get_socket
from domain.lab import delta_e, from_row, to_lab
from domain.reservations import get_lock

router = APIRouter(tags=["Blind color tests"])
READINGS_REQUIRED = 2

READING_FIELDS = (
    "id,lock_id,reader_id,observed_lab,observed_delta_e,passed,note,"
    "submission_key,created_at"
)


def list_reading_rows(conn, lock_id: int):
    return conn.execute(
        f"SELECT {READING_FIELDS} FROM blind_readings WHERE lock_id=%s ORDER BY id",
        (lock_id,),
    ).fetchall()


def visible_readings(rows, actor_id: int):
    """Seal the pair until both readings exist; afterwards reveal both."""
    if len(rows) >= READINGS_REQUIRED:
        return list(rows), False
    return [row for row in rows if row["reader_id"] == actor_id], True


def get_archive(conn, lock_id: int):
    return conn.execute("""
        SELECT lock_id,witness_id,handoff_kind,verdict,observed_lab,observed_delta_e,
               note,witnessed_at,upper_bound_delta_e,blind_reading_ids
        FROM placement_witnesses WHERE lock_id=%s
        """, (lock_id,)).fetchone()


def list_reviews(conn, lock_id: int):
    return conn.execute("""
        SELECT id,lock_id,reading_id,reason,status,created_at,resolved_at
        FROM blind_reading_reviews WHERE lock_id=%s ORDER BY id
        """, (lock_id,)).fetchall()


def verdict_for(lock, archive, reading_count: int) -> str:
    if archive is not None:
        return archive["verdict"]  # 'passed' or 'both_passed'
    if lock["status"] == LockState.REVIEW:
        return "over_line_pending_review"
    if reading_count:
        return "pending"
    return "awaiting"


def state_payload(conn, lock, actor_id: int, *, idempotent: bool = False,
                  replay_reading=None):
    rows = list_reading_rows(conn, lock["id"])
    archive = get_archive(conn, lock["id"])
    reviews = list_reviews(conn, lock["id"])
    readings, sealed = visible_readings(rows, actor_id)
    payload = {
        "lock_id": lock["id"],
        "socket": lock["socket"],
        "bead_code": lock["bead_code"],
        "status": lock["status"],
        "lane": lane_for_lock(lock),
        "upper_bound_delta_e": lock["color_upper_bound"],
        "color_upper_bound": lock["color_upper_bound"],
        "upper_bound_line": lock["upper_bound_line"],
        "upper_bound_basis": lock["upper_bound_basis"],
        "upper_bound_at": lock["upper_bound_at"],
        "required_readings": READINGS_REQUIRED,
        "readings_received": len(rows),
        "sealed": sealed,
        "measurement_verdict": verdict_for(lock, archive, len(rows)),
        "both_passed": archive is not None and archive["verdict"] == "both_passed",
        "review_required": lock["status"] == LockState.REVIEW,
        "handover": archive,
        "blind_readings": readings,
        "reviews": reviews,
        "idempotent": idempotent,
    }
    if replay_reading is not None:
        payload["reading"] = replay_reading
    return payload


@router.post("/bead-locks/{lock_id}/blind-readings", status_code=201)
@router.post("/bead-locks/{lock_id}/readings", status_code=201)
def submit_blind_reading(lock_id: int, body: BlindReadingIn, request: Request,
                         actor=Depends(allow())):
    key = (body.idempotency_key
           or request.headers.get("idempotency-key")
           or request.headers.get("x-idempotency-key")
           or "").strip() or None

    with transaction() as conn:
        # The lock row lock serializes every submission for this reservation,
        # so two simultaneous submissions both land exactly once.
        lock = get_lock(conn, lock_id, lock=True)

        own = conn.execute(
            f"SELECT {READING_FIELDS} FROM blind_readings WHERE lock_id=%s AND reader_id=%s",
            (lock_id, actor["id"]),
        ).fetchone()
        if key is not None:
            keyed = conn.execute(
                f"SELECT {READING_FIELDS} FROM blind_readings "
                "WHERE lock_id=%s AND submission_key=%s",
                (lock_id, key),
            ).fetchone()
            if keyed is not None and keyed["reader_id"] != actor["id"]:
                raise DomainError(409, "Idempotency key was used by a different reader")
            if keyed is not None and own is None:
                own = keyed

        # Retry of an already stored reading: replay the current state without
        # inserting a reading or touching the handover archive. The route keeps
        # its 201 status, matching the queue-dedup convention elsewhere.
        if own is not None:
            return state_payload(conn, lock, actor["id"], idempotent=True, replay_reading=own)

        if lock["status"] != LockState.LOCKED:
            raise DomainError(409, "Reservation is not accepting blind readings")
        if not blind_required(lock):
            raise DomainError(
                409,
                "Reservation upper bound is within the acceptance line; "
                "sign the placement through the witness flow",
            )

        received = conn.execute(
            "SELECT count(*) AS n FROM blind_readings WHERE lock_id=%s", (lock_id,)
        ).fetchone()["n"]
        if received >= READINGS_REQUIRED:
            raise DomainError(409, "Both blind readings are already collected")

        seat = get_socket(conn, lock["socket"])
        found = to_lab(body.observed_rgb)
        measured_delta = round(delta_e(found, from_row(seat, "target")), 4)
        passed = measured_delta <= HANDOVER_COLOR_DELTA

        reading = conn.execute(f"""
            INSERT INTO blind_readings(
                lock_id,reader_id,observed_lab,observed_delta_e,passed,note,submission_key)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            RETURNING {READING_FIELDS}
            """, (lock_id, actor["id"], Jsonb([round(value, 4) for value in found]),
                  measured_delta, passed, body.note, key)).fetchone()

        all_readings = list_reading_rows(conn, lock_id)
        pair_complete = len(all_readings) >= READINGS_REQUIRED

        if not pair_complete:
            return {
                "idempotent": False,
                "reading": reading,
                "lock_id": lock_id,
                "received": len(all_readings),
                "required": READINGS_REQUIRED,
                "sealed": True,
                "pair_complete": False,
                "issued_handover": False,
                "both_passed": False,
                "review_required": False,
                "measurement_verdict": "pending",
                "upper_bound_delta_e": lock["color_upper_bound"],
                "color_upper_bound": lock["color_upper_bound"],
            }

        over_line = [row for row in all_readings if not row["passed"]]
        if not over_line:
            # Both independent measurements pass: issue the handover archive
            # exactly once, in the same transaction as the second reading.
            reading_ids = [row["id"] for row in all_readings]
            worst_delta = max(row["observed_delta_e"] for row in all_readings)
            archive = conn.execute("""
                INSERT INTO placement_witnesses(
                    lock_id,witness_id,observed_lab,observed_delta_e,note,
                    handoff_kind,verdict,upper_bound_delta_e,blind_reading_ids)
                VALUES (%s,NULL,%s,%s,%s,'blind_pair','both_passed',%s,%s)
                RETURNING lock_id,witness_id,handoff_kind,verdict,observed_lab,
                          observed_delta_e,note,witnessed_at,upper_bound_delta_e,blind_reading_ids
                """, (
                    lock_id,
                    Jsonb([row["observed_lab"] for row in all_readings]),
                    worst_delta,
                    f"双盲读数 #{reading_ids[0]}、#{reading_ids[1]} 两份实测 ΔE76 "
                    f"均不超过门槛 {HANDOVER_COLOR_DELTA}（最大 {worst_delta}），出交接档。",
                    lock["color_upper_bound"],
                    Jsonb(reading_ids),
                )).fetchone()
            conn.execute("UPDATE bead_locks SET status='witnessed' WHERE id=%s", (lock_id,))
            return {
                "idempotent": False,
                "reading": reading,
                "lock_id": lock_id,
                "received": len(all_readings),
                "required": READINGS_REQUIRED,
                "sealed": False,
                "pair_complete": True,
                "issued_handover": True,
                "both_passed": True,
                "review_required": False,
                "measurement_verdict": "both_passed",
                "upper_bound_delta_e": lock["color_upper_bound"],
                "color_upper_bound": lock["color_upper_bound"],
                "readings": all_readings,
                "handover": archive,
                "reviews": [],
            }

        # At least one reading crosses the line: keep every over-line reading
        # for review, open review items and park the reservation.
        for row in over_line:
            conn.execute("""
                INSERT INTO blind_reading_reviews(lock_id,reading_id,reason)
                VALUES (%s,%s,%s)
                ON CONFLICT (reading_id) DO NOTHING
                """, (lock_id, row["id"],
                      f"盲测实测色差 ΔE76={row['observed_delta_e']} 超过门槛 "
                      f"{HANDOVER_COLOR_DELTA}，读数留待复核。"))
        conn.execute("UPDATE bead_locks SET status='review' WHERE id=%s", (lock_id,))
        reviews = list_reviews(conn, lock_id)
        return {
            "idempotent": False,
            "reading": reading,
            "lock_id": lock_id,
            "received": len(all_readings),
            "required": READINGS_REQUIRED,
            "sealed": False,
            "pair_complete": True,
            "issued_handover": False,
            "both_passed": False,
            "review_required": True,
            "measurement_verdict": "over_line_pending_review",
            "upper_bound_delta_e": lock["color_upper_bound"],
            "color_upper_bound": lock["color_upper_bound"],
            "readings": all_readings,
            "handover": None,
            "reviews": reviews,
        }


@router.get("/bead-locks/{lock_id}/blind-readings")
@router.get("/bead-locks/{lock_id}/readings")
def get_blind_readings(lock_id: int, actor=Depends(allow())):
    with transaction() as conn:
        lock = get_lock(conn, lock_id)
        rows = list_reading_rows(conn, lock_id)
        visible, sealed = visible_readings(rows, actor["id"])
        return {
            "lock_id": lock_id,
            "bead_code": lock["bead_code"],
            "status": lock["status"],
            "required": READINGS_REQUIRED,
            "received": len(rows),
            "sealed": sealed,
            "readings": visible,
        }


@router.get("/bead-locks/{lock_id}/handover")
@router.get("/bead-locks/{lock_id}/handoff")
def get_handover(lock_id: int, actor=Depends(allow())):
    """Handover query: the reservation-time upper bound and the measured verdict."""
    with transaction() as conn:
        lock = get_lock(conn, lock_id)
        return state_payload(conn, lock, actor["id"])


@router.get("/bead-locks/{lock_id}")
def get_lock_detail(lock_id: int, actor=Depends(allow())):
    """Canonical reservation view: frozen upper bound, lane and measured verdict."""
    with transaction() as conn:
        lock = get_lock(conn, lock_id)
        return state_payload(conn, lock, actor["id"])


@router.get("/blind-reviews")
def list_blind_reviews(limit: int = Query(50, ge=1, le=200), _actor=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute("""
            SELECT rv.id,rv.lock_id,rv.reading_id,rv.reason,rv.status,
                   rv.created_at,rv.resolved_at,
                   l.socket,l.bead_code,l.status AS lock_status,
                   r.reader_id,r.observed_lab,r.observed_delta_e,r.passed,
                   r.note AS reading_note,r.created_at AS reading_at
            FROM blind_reading_reviews rv
            JOIN blind_readings r ON r.id = rv.reading_id
            JOIN bead_locks l ON l.id = rv.lock_id
            ORDER BY rv.id DESC LIMIT %s
            """, (limit,)).fetchall()
        return {"reviews": rows}
