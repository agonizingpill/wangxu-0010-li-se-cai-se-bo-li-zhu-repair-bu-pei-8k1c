"""Archive simulated final placements under a distinct, color-checked witness.

The single-witness lane is only used when the reservation's frozen seated
color-difference upper bound is computable and within the acceptance line.
When the bound crosses the line or cannot be computed, the reservation must
go through the two-person blind readings in :mod:`domain.blind`; the original
witness permissions and the distinct-staff rule are unchanged.
"""
from fastapi import APIRouter, Depends, Query
from psycopg.types.json import Jsonb

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.color_bound import HANDOVER_COLOR_DELTA, blind_required
from domain.contracts import LockState, WitnessIn
from domain.intake import get_socket
from domain.lab import delta_e, from_row, to_lab
from domain.reservations import get_lock

router = APIRouter(tags=["Placement witness"])
WITNESS_COLOR_DELTA = HANDOVER_COLOR_DELTA

COMPLETED_SELECT = """
    SELECT l.id AS lock_id,l.socket,l.bead_code,b.archive_lot,s.object_code,
           w.witness_id,w.handoff_kind,w.verdict,w.verdict AS measurement_verdict,
           w.observed_lab,w.observed_delta_e,w.note,w.witnessed_at,
           l.color_upper_bound AS color_upper_bound,
           l.color_upper_bound AS upper_bound_delta_e,
           l.upper_bound_line AS upper_bound_line,
           l.upper_bound_basis AS upper_bound_basis,
           w.upper_bound_delta_e AS archive_upper_bound_delta_e,
           w.blind_reading_ids,
           (SELECT jsonb_agg(jsonb_build_object(
                       'id',r.id,'reader_id',r.reader_id,
                       'observed_delta_e',r.observed_delta_e,'passed',r.passed,
                       'created_at',r.created_at) ORDER BY r.id)
              FROM blind_readings r WHERE r.lock_id=l.id) AS blind_readings
    FROM placement_witnesses w JOIN bead_locks l ON l.id=w.lock_id
    JOIN empty_sockets s ON s.code=l.socket JOIN bead_inventory b ON b.code=l.bead_code
"""


@router.post("/bead-locks/{lock_id}/witness", status_code=201)
def witness(lock_id: int, body: WitnessIn, actor=Depends(allow("admin"))):
    with transaction() as conn:
        row = get_lock(conn, lock_id, lock=True)
        if row["status"] != LockState.LOCKED:
            raise DomainError(409, "Placement is not awaiting a witness")
        if row["locked_by"] == actor["id"]:
            raise DomainError(409, "Reservation and placement need distinct staff")
        if row["bead_code"] != body.bead_code:
            raise DomainError(409, "Witness bead code differs from the reserved spare")
        # The witness follows the upper bound frozen on the reservation order
        # at reservation time; an over-line or missing bound forces blind tests.
        if blind_required(row):
            raise DomainError(
                409,
                "Reservation-time color upper bound crosses the acceptance line "
                "or is unavailable; two sealed blind readings are required",
            )
        seat = get_socket(conn, row["socket"])
        found = to_lab(body.observed_rgb)
        measured_delta = round(delta_e(found, from_row(seat, "target")), 4)
        if measured_delta > WITNESS_COLOR_DELTA:
            raise DomainError(409, "Observed placement does not meet final optical tolerance")
        certificate = conn.execute("""
            INSERT INTO placement_witnesses(
                lock_id,witness_id,observed_lab,observed_delta_e,note,
                handoff_kind,verdict,upper_bound_delta_e)
            VALUES (%s,%s,%s,%s,%s,'single_witness','passed',%s)
            RETURNING lock_id,witness_id,handoff_kind,verdict,observed_lab,
                      observed_delta_e,note,witnessed_at,upper_bound_delta_e
            """, (lock_id, actor["id"], Jsonb([round(value, 4) for value in found]),
                  measured_delta, body.note, row["color_upper_bound"])).fetchone()
        conn.execute("UPDATE bead_locks SET status='witnessed' WHERE id=%s", (lock_id,))
        return {"bead_code": row["bead_code"], "socket": row["socket"],
                "color_upper_bound": row["color_upper_bound"],
                "upper_bound_delta_e": row["color_upper_bound"],
                "upper_bound_basis": row["upper_bound_basis"], **certificate}


@router.get("/completed-placements")
def completed(artifact: str | None = None, limit: int = Query(20, ge=1, le=100), _actor=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute(
            COMPLETED_SELECT + """
            WHERE (%s::text IS NULL OR s.object_code=%s)
            ORDER BY w.witnessed_at DESC,w.lock_id DESC LIMIT %s
            """, (artifact, artifact, limit)).fetchall()
        return {"placements": rows}
