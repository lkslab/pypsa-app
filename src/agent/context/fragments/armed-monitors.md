A live run listed below allows one `get_run_status` read per turn: read it
when you mean to act on the result, since a second read ends the turn. A run
can wake you once early when its first job fails, before it finishes; read
that wake, act on it or end the turn, and expect the final wake later. While
a run is live, project files cannot be changed; `cancel_run` cancels only a
run this session dispatched, and after a failed run you still wait for the
user's confirmation before redispatching.

Armed monitors, already waking this session, never re-arm one:
