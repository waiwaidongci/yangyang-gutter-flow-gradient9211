CREATE TABLE model_incumbent (
    id smallint PRIMARY KEY CHECK (id = 1),
    run_id uuid NOT NULL REFERENCES runs(id),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE model_comparisons (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    incumbent_run_id uuid NOT NULL REFERENCES runs(id),
    challenger_run_id uuid NOT NULL REFERENCES runs(id),
    points jsonb NOT NULL CHECK (jsonb_typeof(points) = 'array'),
    point_count integer NOT NULL CHECK (point_count >= 1),
    required_points integer NOT NULL,
    lock_sha256 char(64) NOT NULL,
    incumbent_predictions jsonb NOT NULL CHECK (jsonb_typeof(incumbent_predictions) = 'object'),
    challenger_predictions jsonb NOT NULL CHECK (jsonb_typeof(challenger_predictions) = 'object'),
    revealed jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(revealed) = 'object'),
    revealed_count integer NOT NULL DEFAULT 0 CHECK (revealed_count >= 0),
    metrics jsonb,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending','ready','approved','rejected','stale')),
    blocked_reason text,
    verdict text CHECK (verdict IN ('approve','reject')),
    review_note text CHECK (review_note IS NULL OR char_length(review_note) BETWEEN 8 AND 600),
    reviewer_id uuid REFERENCES users(id),
    request_key text,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    reviewed_at timestamptz,
    UNIQUE (created_by, request_key),
    CHECK (incumbent_run_id <> challenger_run_id),
    CHECK (required_points BETWEEN 1 AND point_count),
    CHECK (revealed_count <= point_count),
    CHECK ((state = 'approved') = (verdict = 'approve')),
    CHECK ((state = 'rejected') = (verdict = 'reject'))
);

CREATE INDEX model_comparisons_list ON model_comparisons (created_at DESC, id DESC);
CREATE INDEX model_comparisons_state ON model_comparisons (state, incumbent_run_id);
