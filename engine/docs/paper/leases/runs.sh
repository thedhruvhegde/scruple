#!/bin/sh
# Every timed run in the paper: three rounds in the same order, one run at a time, about 55
# minutes. From engine/, with the environment active. $HEAVY may hold a wrapper command.
set -e
run() { $HEAVY python docs/paper/leases/experiments.py load "$@"; }
for round in 1 2 3; do
  run nothing@20000:50 lease@20000:50
  run stale@20000:50 lease@200:50
  run authorize@200:50 sqlite@200:50
  run postgres@200:50 http@200:50
  run stale_max lease_max authorize_max sqlite_max postgres_one_max postgres_many_max http_max \
    nothing@1000 nothing@5000 nothing@50000 nothing@100000 \
    lease@1000 lease@5000 lease@50000 lease@100000
  for method in authorize sqlite postgres http; do
    set -- "$@" $method@500 $method@1000 $method@2000 $method@4000
  done
  run "$@"
  set --
done
# can the background thread sign and write for as long as it takes?
for round in 1 2 3; do run lease@40000:25 lease@60000:25; done
# a later session: one transaction for all the payments that are due, next to a lease and a
# lease without its background thread
group() { $HEAVY python docs/paper/leases/experiments.py group "$@"; }
for round in 1 2 3; do
  group lease@20000:50 alone@20000:50
  group sqlite_group@20000:50 postgres_group@20000:50
  group sqlite_group@100000:10 postgres_group@100000:10
done
