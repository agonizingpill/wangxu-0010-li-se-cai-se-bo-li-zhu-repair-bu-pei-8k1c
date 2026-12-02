-- Reservation-time seated color-difference upper bound, two-person blind
-- readings and the unified handover archive. The bound is snapshotted on the
-- reservation order (bead_locks) and never recomputed from later calibration.

ALTER TABLE bead_locks ADD COLUMN color_upper_bound double precision;
ALTER TABLE bead_locks ADD COLUMN upper_bound_line double precision NOT NULL DEFAULT 7.0;
ALTER TABLE bead_locks ADD COLUMN upper_bound_basis jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE bead_locks ADD COLUMN upper_bound_at timestamptz NOT NULL DEFAULT now();

-- A blind pair with an over-line reading parks the reservation in review:
-- the readings are retained for a follow-up review and the seat/bead stay
-- occupied, so the active-reservation indexes must cover this state too.
ALTER TABLE bead_locks DROP CONSTRAINT IF EXISTS bead_locks_status_check;
ALTER TABLE bead_locks ADD CONSTRAINT bead_locks_status_check
    CHECK (status IN ('locked', 'withdrawn', 'witnessed', 'review'));

DROP INDEX IF EXISTS bead_has_one_active_socket;
DROP INDEX IF EXISTS socket_has_one_active_bead;
CREATE UNIQUE INDEX bead_has_one_active_socket
    ON bead_locks(bead_code) WHERE status IN ('locked', 'witnessed', 'review');
CREATE UNIQUE INDEX socket_has_one_active_bead
    ON bead_locks(socket) WHERE status IN ('locked', 'witnessed', 'review');

-- One sealed reading per blind tester per reservation. The unique
-- (lock_id, reader_id) constraint also makes a retried submission from the
-- same account a replay instead of a second reading.
CREATE TABLE blind_readings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lock_id bigint NOT NULL REFERENCES bead_locks(id),
    reader_id bigint NOT NULL REFERENCES users(id),
    observed_lab jsonb NOT NULL CHECK (jsonb_typeof(observed_lab) = 'array'),
    observed_delta_e double precision NOT NULL CHECK (observed_delta_e >= 0),
    passed boolean NOT NULL,
    note text NOT NULL,
    submission_key text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT blind_reading_one_per_reader UNIQUE (lock_id, reader_id)
);
CREATE UNIQUE INDEX blind_reading_submission_key
    ON blind_readings(lock_id, submission_key) WHERE submission_key IS NOT NULL;
CREATE INDEX blind_readings_lock ON blind_readings(lock_id, id);

-- Over-line readings are never deleted; each one opens a review item.
CREATE TABLE blind_reading_reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lock_id bigint NOT NULL REFERENCES bead_locks(id),
    reading_id bigint NOT NULL UNIQUE REFERENCES blind_readings(id),
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz
);
CREATE INDEX blind_reading_reviews_lock ON blind_reading_reviews(lock_id);

-- placement_witnesses stays the single handover archive (one row per lock).
-- The blind-pair lane issues the same archive once both readings pass; the
-- single-witness lane keeps its original shape and permissions.
ALTER TABLE placement_witnesses ALTER COLUMN witness_id DROP NOT NULL;
ALTER TABLE placement_witnesses ADD COLUMN handoff_kind text NOT NULL DEFAULT 'single_witness'
    CHECK (handoff_kind IN ('single_witness', 'blind_pair'));
ALTER TABLE placement_witnesses ADD COLUMN verdict text NOT NULL DEFAULT 'passed'
    CHECK (verdict IN ('passed', 'both_passed'));
ALTER TABLE placement_witnesses ADD COLUMN upper_bound_delta_e double precision;
ALTER TABLE placement_witnesses ADD COLUMN blind_reading_ids jsonb
    CHECK (blind_reading_ids IS NULL OR jsonb_typeof(blind_reading_ids) = 'array');
