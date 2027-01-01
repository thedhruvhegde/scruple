#!/bin/sh
# Every timed run in the paper: three rounds, each in the same order, one run at a time.
# About an hour. From engine/, with the environment active. $HEAVY may hold a wrapper command.
set -e
run() { $HEAVY python docs/paper/leases/experiments.py load "$@"; }
for round in 1 2 3; do
  for case in nothing_20000 stale_20000 lease_20000 lease_200 sqlite_200 postgres_one_200 \
    authorize_200 http_200; do
    run $case
  done
  run stale_max lease_max authorize_max sqlite_max postgres_one_max postgres_many_max http_max
  run nothing@1000 nothing@5000 nothing@20000 nothing@50000 nothing@100000
  run lease@1000 lease@5000 lease@20000 lease@50000 lease@100000
  for method in authorize sqlite postgres http; do
    run $method@200 $method@500 $method@1000 $method@2000 $method@4000
  done
done
