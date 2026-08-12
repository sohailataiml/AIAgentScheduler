#!/usr/bin/env bash
# Both ARQ processes in one container.
#
# bash, not sh: `/bin/sh` in the python:3.12-slim base is dash, which has no
# `wait -n`. Without it there is no way to notice that *one* of two children
# died, which is the entire point of this script.
#
# Compose runs `worker` and `scheduler` as separate services, and that
# separation is deliberate: they consume different Redis queues, so scaling
# workers never multiplies scheduled firings and a worker never pops a cron job
# it cannot execute. That property is a function of the *queues*, not of the
# container boundary, so packing both processes into one billed service
# preserves it exactly.
#
# What is genuinely lost is independent scaling and independent restart. For a
# demo deployment that is the right trade; for production, split this back into
# two services (the blueprint has the commented-out form).
#
# `set -e` plus `wait -n` is the important part: if either process dies, this
# script exits non-zero and the platform restarts the container. Without it, a
# dead scheduler would leave a "healthy" service that silently stops firing
# schedules and sweeping leases - the worst kind of failure, because nothing
# reports it.
set -eu

# Optional schema upgrade, off by default.
#
# Compose has a dedicated one-shot `migrate` service and everything else waits
# for it to exit 0. A host without that ordering primitive needs somewhere else
# to own it, and a pre-deploy hook is not always available - Render, for one,
# silently ignores `preDeployCommand` on its free plan, which produces a live
# API talking to a database that has no tables.
#
# This container is the right owner because there is exactly one of it. Putting
# it on the API instead would run migrations concurrently in every replica the
# moment the API is scaled past one.
#
# `alembic upgrade head` is idempotent and the seed leaves existing rows alone,
# so a restart re-runs both harmlessly. The API reports `migrations: error`
# until this finishes, which is readiness doing its job rather than a fault.
if [ "${RUN_MIGRATIONS_ON_START:-false}" = "true" ]; then
    echo "upgrading the schema before starting any worker"
    alembic upgrade head
    echo "seeding the workspace (idempotent)"
    python -m yuno.scripts.seed
fi

echo "starting arq worker (jobs queue)"
arq yuno.workers.main.WorkerSettings &
worker_pid=$!

echo "starting arq scheduler (cron queue)"
arq yuno.workers.main.SchedulerSettings &
scheduler_pid=$!

# Forward shutdown so a deploy or scale-down stops both cleanly, letting each
# finish its in-flight job rather than having its lease expire into recovery.
terminate() {
    echo "shutting down both ARQ processes"
    kill -TERM "$worker_pid" "$scheduler_pid" 2>/dev/null || true
    wait "$worker_pid" "$scheduler_pid" 2>/dev/null || true
    exit 0
}
trap terminate TERM INT

# Exit as soon as *either* process does, so a half-dead container is replaced
# rather than left running in a state nobody is monitoring.
wait -n "$worker_pid" "$scheduler_pid"
status=$?
echo "an ARQ process exited with status ${status}; stopping the container"
kill -TERM "$worker_pid" "$scheduler_pid" 2>/dev/null || true
exit "${status}"
