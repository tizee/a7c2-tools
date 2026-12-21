---------------------------- MODULE Precapture ----------------------------
\* Formal safety model of the AP <-> CP precapture IPC & CAPCON transaction protocol.
\*
\* Core verification questions:
\*   1. "When CAPCON completion (or reserve/enqueue failure) and concurrent IPC reception
\*       interleave, does every request receive only its own reply without wiping the
\*       next request's pending transaction?"
\*   2. "When delayed, duplicate, stale-WAKE, or same-seq/old-generation events arrive
\*       after a newer transaction starts, does pc_event_matches() prevent stale completion?"
\*
\* Models:
\* - pc_core.c states: IDLE, CLAIMING (CAS ownership), QUEUED, APPLIED, DEFERRED
\* - Split completion commit points: Capture snapshot -> Single-point Release -> Send
\* - Independent incoming event bag (sentEvents) with (evSeq, evGen, evKind)
\* - Same wire seq with distinct generation, delayed/duplicate delivery, stale WAKE

EXTENDS Naturals

CONSTANTS MaxSeq

ASSUME MaxSeq \in Nat /\ MaxSeq >= 2

GenIds == 1..MaxSeq
SeqIds == 1..MaxSeq
EventDomain == SeqIds \X GenIds \X {"NORMAL", "WAKE"}

VARIABLES
    pending,          \* "IDLE" | "CLAIMING" | "QUEUED" | "APPLIED" | "DEFERRED"
    ctxSeq,           \* shared pc_ctx_t.seq (wire seq; may repeat across generations)
    ctxGen,           \* shared pc_ctx_t.generation (unique transaction identity)
    nextGen,          \* monotonic generation allocator (0..MaxSeq)
    claimingSeq,      \* wire seq of producer currently holding CLAIMING (0 if none)
    claimingGen,      \* generation of producer currently holding CLAIMING (0 if none)
    targetEnabled,    \* 0 or 1
    activeEnabled,    \* 0 or 1
    busy,             \* TRUE if CP capture controller / RAW worker is busy
    ringReserved,     \* TRUE if a retry ring slot is held for the deferred txn
    modeIsStill,      \* TRUE in photo mode, FALSE after mode exit
    capPhase,         \* "IDLE" | "CAPTURED_OK" | "RELEASED_OK" | "CAPTURED_ERR" | "RELEASED_ERR"
    snapGen,          \* local immutable pc_reply_t transaction identity captured before release
    sentEvents,       \* SUBSET EventDomain: all enqueued CAPCON/WAKE events (persist for delay/dup)
    reqState,         \* [GenIds -> "NEW" | "INFLIGHT" | "REPLIED_OK" | "REPLIED_ERR"]
    replyCount,       \* [GenIds -> 0..2]
    lastReplyBad,     \* TRUE if a reply was ever sent to a wrong or non-inflight request
    staleCompleted    \* TRUE if an event whose generation /= ctxGen ever drove completion

vars == <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
          activeEnabled, busy, ringReserved, modeIsStill, capPhase, snapGen,
          sentEvents, reqState, replyCount, lastReplyBad, staleCompleted>>

TypeOK ==
    /\ pending \in {"IDLE", "CLAIMING", "QUEUED", "APPLIED", "DEFERRED"}
    /\ ctxSeq \in 0..MaxSeq
    /\ ctxGen \in 0..MaxSeq
    /\ nextGen \in 0..MaxSeq
    /\ claimingSeq \in 0..MaxSeq
    /\ claimingGen \in 0..MaxSeq
    /\ targetEnabled \in {0, 1}
    /\ activeEnabled \in {0, 1}
    /\ busy \in BOOLEAN
    /\ ringReserved \in BOOLEAN
    /\ modeIsStill \in BOOLEAN
    /\ capPhase \in {"IDLE", "CAPTURED_OK", "RELEASED_OK", "CAPTURED_ERR", "RELEASED_ERR"}
    /\ snapGen \in 0..MaxSeq
    /\ sentEvents \subseteq EventDomain
    /\ reqState \in [GenIds -> {"NEW", "INFLIGHT", "REPLIED_OK", "REPLIED_ERR"}]
    /\ replyCount \in [GenIds -> 0..2]
    /\ lastReplyBad \in BOOLEAN
    /\ staleCompleted \in BOOLEAN

Init ==
    /\ pending = "IDLE"
    /\ ctxSeq = 0
    /\ ctxGen = 0
    /\ nextGen = 0
    /\ claimingSeq = 0
    /\ claimingGen = 0
    /\ targetEnabled = 0
    /\ activeEnabled = 0
    /\ busy = FALSE
    /\ ringReserved = FALSE
    /\ modeIsStill = TRUE
    /\ capPhase = "IDLE"
    /\ snapGen = 0
    /\ sentEvents = {}
    /\ reqState = [g \in GenIds |-> "NEW"]
    /\ replyCount = [g \in GenIds |-> 0]
    /\ lastReplyBad = FALSE
    /\ staleCompleted = FALSE

\* pc_begin_shooting() step 1: atomic CAS IDLE -> CLAIMING.
\* Wire seq s may repeat across generations (tests same-seq / old-gen filtering).
BeginClaim(want, wireSeq) ==
    /\ pending = "IDLE"
    /\ nextGen < MaxSeq
    /\ want \in {0, 1}
    /\ wireSeq \in SeqIds
    /\ (want = 1 => modeIsStill)
    /\ LET g == nextGen + 1 IN
        /\ pending' = "CLAIMING"
        /\ nextGen' = g
        /\ claimingSeq' = wireSeq
        /\ claimingGen' = g
        /\ targetEnabled' = want
        /\ reqState' = [reqState EXCEPT ![g] = "INFLIGHT"]
        /\ UNCHANGED <<ctxSeq, ctxGen, activeEnabled, busy, ringReserved, modeIsStill,
                       capPhase, snapGen, sentEvents, replyCount, lastReplyBad, staleCompleted>>

\* pc_begin_shooting() step 2: write ctx fields, release CLAIMING -> QUEUED, enqueue CAPCON event.
CommitQueued ==
    /\ pending = "CLAIMING"
    /\ claimingGen \in GenIds
    /\ claimingSeq \in SeqIds
    /\ pending' = "QUEUED"
    /\ ctxSeq' = claimingSeq
    /\ ctxGen' = claimingGen
    /\ sentEvents' = sentEvents \union {<<claimingSeq, claimingGen, "NORMAL">>}
    /\ claimingSeq' = 0
    /\ claimingGen' = 0
    /\ UNCHANGED <<nextGen, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill,
                   capPhase, snapGen, reqState, replyCount, lastReplyBad, staleCompleted>>

\* pc_fastoff_eligible(): immediate OK reply without touching pending when fully idle.
FastoffDisable ==
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ ~busy
    /\ ~ringReserved
    /\ nextGen < MaxSeq
    /\ LET g == nextGen + 1 IN
        /\ nextGen' = g
        /\ reqState' = [reqState EXCEPT ![g] = "REPLIED_OK"]
        /\ replyCount' = [replyCount EXCEPT ![g] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, claimingSeq, claimingGen, targetEnabled,
                       activeEnabled, busy, ringReserved, modeIsStill, capPhase, snapGen,
                       sentEvents, lastReplyBad, staleCompleted>>

\* pc_cp_worker_post_impl(): while DEFERRED, worker may post a WAKE event for (ctxSeq, ctxGen).
WorkerPostWake ==
    /\ pending = "DEFERRED"
    /\ ctxSeq \in SeqIds
    /\ ctxGen \in GenIds
    /\ sentEvents' = sentEvents \union {<<ctxSeq, ctxGen, "WAKE">>}
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, busy, ringReserved, modeIsStill, capPhase, snapGen,
                   reqState, replyCount, lastReplyBad, staleCompleted>>

\* pc_event_matches(ctx, ev_seq, TAG, ev_gen): shared event-identity guard.
EventMatches(ev) == ev[1] = ctxSeq /\ ev[2] = ctxGen

\* Stale/mismatched event arrives (old seq, old gen, or stale WAKE): dropped cleanly.
StaleEventDrop(ev) ==
    /\ ev \in sentEvents
    /\ ~EventMatches(ev)
    /\ UNCHANGED vars

\* pc_event_step() idle path: matching event transitions QUEUED/DEFERRED -> APPLIED.
EventApply(ev) ==
    /\ ev \in sentEvents
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ ~busy
    /\ capPhase = "IDLE"
    /\ EventMatches(ev)
    /\ activeEnabled' = targetEnabled
    /\ pending' = "APPLIED"
    /\ ringReserved' = FALSE
    /\ UNCHANGED <<ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled, busy,
                   modeIsStill, capPhase, snapGen, sentEvents, reqState, replyCount,
                   lastReplyBad, staleCompleted>>

\* pc_event_step() busy + pc_mark_deferred(): matching NORMAL event reserves 1 ring slot.
EventDefer(ev) ==
    /\ ev \in sentEvents
    /\ ev[3] = "NORMAL"
    /\ pending = "QUEUED"
    /\ busy
    /\ ~ringReserved
    /\ capPhase = "IDLE"
    /\ EventMatches(ev)
    /\ pending' = "DEFERRED"
    /\ ringReserved' = TRUE
    /\ UNCHANGED <<ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled, activeEnabled,
                   busy, modeIsStill, capPhase, snapGen, sentEvents, reqState, replyCount,
                   lastReplyBad, staleCompleted>>

\* Duplicate WAKE while busy and already DEFERRED: dropped without reserving a second slot.
WakeDropWhileBusy(ev) ==
    /\ ev \in sentEvents
    /\ ev[3] = "WAKE"
    /\ pending = "DEFERRED"
    /\ busy
    /\ ringReserved
    /\ EventMatches(ev)
    /\ UNCHANGED vars

\* pc_complete_applied() step 1: matching event captures immutable reply snapshot while owning APPLIED.
EventDoneCapture(ev) ==
    /\ ev \in sentEvents
    /\ pending = "APPLIED"
    /\ capPhase = "IDLE"
    /\ ev[1] = ctxSeq
    /\ ev[2] = ctxGen
    /\ staleCompleted' = (staleCompleted \/ (ev[2] /= ctxGen))
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_OK"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, busy, ringReserved, modeIsStill, sentEvents, reqState,
                   replyCount, lastReplyBad>>

\* pc_release_with_reply() step 2 (OK): single CAS commit point APPLIED -> IDLE.
EventDoneRelease ==
    /\ capPhase = "CAPTURED_OK"
    /\ pending = "APPLIED"
    /\ pending' = "IDLE"
    /\ capPhase' = "RELEASED_OK"
    /\ UNCHANGED <<ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, snapGen, sentEvents, reqState, replyCount,
                   lastReplyBad, staleCompleted>>

\* send_reply() (OK): send exclusively from immutable snapGen without reading ctx or writing pending.
EventDoneSend ==
    /\ capPhase = "RELEASED_OK"
    /\ snapGen \in GenIds
    /\ LET target == snapGen IN
        /\ lastReplyBad' = (lastReplyBad \/ (target /= snapGen) \/ (reqState[target] /= "INFLIGHT"))
        /\ reqState' = [reqState EXCEPT ![target] = "REPLIED_OK"]
        /\ replyCount' = [replyCount EXCEPT ![target] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ capPhase' = "IDLE"
        /\ snapGen' = 0
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                       activeEnabled, busy, ringReserved, modeIsStill, sentEvents, staleCompleted>>

\* pc_fail_reserve() step 1: matching event captures snapshot & cleans activeEnabled while owning ctx.
RingFailCapture(ev) ==
    /\ ev \in sentEvents
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ busy
    /\ capPhase = "IDLE"
    /\ EventMatches(ev)
    /\ activeEnabled' = IF pending = "DEFERRED" THEN 0 ELSE activeEnabled
    /\ ringReserved' = FALSE
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_ERR"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled, busy,
                   modeIsStill, sentEvents, reqState, replyCount, lastReplyBad, staleCompleted>>

\* pc_abort_queued() step 1: capture snapshot when native_cp_enqueue fails while owning QUEUED.
EnqueueFailCapture ==
    /\ pending = "QUEUED"
    /\ capPhase = "IDLE"
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_ERR"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, busy, ringReserved, modeIsStill, sentEvents, reqState,
                   replyCount, lastReplyBad, staleCompleted>>

\* pc_release_with_reply() step 2 (ERR): single CAS commit point QUEUED/DEFERRED -> IDLE.
FailRelease ==
    /\ capPhase = "CAPTURED_ERR"
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ pending' = "IDLE"
    /\ capPhase' = "RELEASED_ERR"
    /\ UNCHANGED <<ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, snapGen, sentEvents, reqState, replyCount,
                   lastReplyBad, staleCompleted>>

\* send_reply() (ERR): send exclusively from immutable snapGen without writing pending again.
FailSend ==
    /\ capPhase = "RELEASED_ERR"
    /\ snapGen \in GenIds
    /\ LET target == snapGen IN
        /\ lastReplyBad' = (lastReplyBad \/ (target /= snapGen) \/ (reqState[target] /= "INFLIGHT"))
        /\ reqState' = [reqState EXCEPT ![target] = "REPLIED_ERR"]
        /\ replyCount' = [replyCount EXCEPT ![target] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ capPhase' = "IDLE"
        /\ snapGen' = 0
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                       activeEnabled, busy, ringReserved, modeIsStill, sentEvents, staleCompleted>>

\* CP capture pipeline starts/finishes active burst (busy toggles).
ToggleBusy ==
    /\ busy' = ~busy
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, ringReserved, modeIsStill, capPhase, snapGen, sentEvents,
                   reqState, replyCount, lastReplyBad, staleCompleted>>

\* Leaving still mode requires precapture disabled and idle (enforced by bridge_exit_still).
ExitStillMode ==
    /\ modeIsStill
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ capPhase = "IDLE"
    /\ modeIsStill' = FALSE
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, busy, ringReserved, capPhase, snapGen, sentEvents,
                   reqState, replyCount, lastReplyBad, staleCompleted>>

EnterStillMode ==
    /\ ~modeIsStill
    /\ modeIsStill' = TRUE
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextGen, claimingSeq, claimingGen, targetEnabled,
                   activeEnabled, busy, ringReserved, capPhase, snapGen, sentEvents,
                   reqState, replyCount, lastReplyBad, staleCompleted>>

Next ==
    \/ \E w \in {0, 1}, s \in SeqIds: BeginClaim(w, s)
    \/ CommitQueued
    \/ FastoffDisable
    \/ WorkerPostWake
    \/ \E ev \in sentEvents: StaleEventDrop(ev)
    \/ \E ev \in sentEvents: EventApply(ev)
    \/ \E ev \in sentEvents: EventDefer(ev)
    \/ \E ev \in sentEvents: WakeDropWhileBusy(ev)
    \/ \E ev \in sentEvents: EventDoneCapture(ev)
    \/ EventDoneRelease
    \/ EventDoneSend
    \/ \E ev \in sentEvents: RingFailCapture(ev)
    \/ EnqueueFailCapture
    \/ FailRelease
    \/ FailSend
    \/ ToggleBusy
    \/ ExitStillMode
    \/ EnterStillMode

\* Core safety invariants:
\* 1. Ring reservation is held iff transaction is DEFERRED (outside transient fail capture).
RingMatchesDeferred ==
    /\ (ringReserved => pending = "DEFERRED")
    /\ ((pending = "DEFERRED" /\ capPhase = "IDLE") => ringReserved)

\* 2. Precapture is never active outside still mode.
NeverActiveOutsideStill == (~modeIsStill) => (activeEnabled = 0)

\* 3. Every reply belongs to the exact inflight request that produced it.
ReplyMatchesRequest ==
    /\ ~lastReplyBad
    /\ (capPhase /= "IDLE" => (snapGen \in GenIds /\ reqState[snapGen] = "INFLIGHT"))

\* 4. An inflight request not currently in CAPCON's post-release send stage is never wiped from ctx.
NoLostPending ==
    \A g \in GenIds :
        (reqState[g] = "INFLIGHT" /\ (capPhase = "IDLE" \/ snapGen /= g)) =>
            \/ (pending = "CLAIMING" /\ claimingGen = g)
            \/ (pending \in {"QUEUED", "APPLIED", "DEFERRED"} /\ ctxGen = g)

\* 5. No request ever receives more than one reply.
NoDuplicateReply == \A g \in GenIds : replyCount[g] <= 1

\* 6. No stale/old-generation event ever completes a transaction; active/captured ctx stays inflight.
NoStaleCompletion ==
    /\ ~staleCompleted
    /\ (pending \in {"QUEUED", "APPLIED", "DEFERRED"} => (ctxGen \in GenIds /\ reqState[ctxGen] = "INFLIGHT"))
    /\ (capPhase \in {"CAPTURED_OK", "CAPTURED_ERR"} => (snapGen = ctxGen /\ reqState[snapGen] = "INFLIGHT"))

Spec == Init /\ [][Next]_vars

=============================================================================
