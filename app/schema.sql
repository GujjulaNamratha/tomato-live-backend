CREATE TABLE IF NOT EXISTS actors (
 id text PRIMARY KEY, role text NOT NULL CHECK(role IN ('customer','restaurant','rider','admin')),
 email text UNIQUE, password_hash text, lat double precision, lng double precision,
 capacity int NOT NULL DEFAULT 0, active int NOT NULL DEFAULT 0, reserved int NOT NULL DEFAULT 0,
 CHECK(active >= 0 AND reserved >= 0 AND active + reserved <= capacity)
);
CREATE TABLE IF NOT EXISTS orders (
 id text PRIMARY KEY, customer_id text NOT NULL REFERENCES actors(id),
 restaurant_id text NOT NULL REFERENCES actors(id), rider_id text REFERENCES actors(id),
 status text NOT NULL DEFAULT 'PLACED' CHECK(status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
 total numeric(14,2) NOT NULL CHECK(total > 0), paid boolean NOT NULL DEFAULT false,
 refund_required boolean NOT NULL DEFAULT false,
 pickup_lat double precision NOT NULL, pickup_lng double precision NOT NULL,
 drop_lat double precision NOT NULL, drop_lng double precision NOT NULL,
 items jsonb NOT NULL DEFAULT '[]', idem_key text NOT NULL, request_hash text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 ready_at timestamptz, assigned_at timestamptz, picked_up_at timestamptz,
 UNIQUE(customer_id,idem_key)
);
CREATE TABLE IF NOT EXISTS offers (
 id text PRIMARY KEY, order_id text NOT NULL REFERENCES orders(id), rider_id text NOT NULL REFERENCES actors(id),
 status text NOT NULL CHECK(status IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), expires_at timestamptz NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer ON offers(order_id) WHERE status='PENDING';
CREATE UNIQUE INDEX IF NOT EXISTS one_accepted_offer ON offers(order_id) WHERE status='ACCEPTED';
CREATE INDEX IF NOT EXISTS rider_offers ON offers(rider_id,status,expires_at);
CREATE INDEX IF NOT EXISTS order_offers ON offers(order_id);
CREATE INDEX IF NOT EXISTS order_rider ON orders(rider_id,status);
CREATE TABLE IF NOT EXISTS payments (
 id text PRIMARY KEY, order_id text NOT NULL REFERENCES orders(id),
 amount numeric(14,2) NOT NULL, payload_hash text NOT NULL,
 processed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS dispatch_jobs (
 id bigserial PRIMARY KEY, order_id text NOT NULL REFERENCES orders(id),
 offer_id text REFERENCES offers(id), due_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS jobs_due ON dispatch_jobs(due_at,id);
