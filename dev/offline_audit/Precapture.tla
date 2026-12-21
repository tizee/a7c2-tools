---------------------------- MODULE Precapture ----------------------------
\* Formal safety model of the AP <-> CP precapture IPC & CAPCON transaction protocol.
\*
\* Core verification question:
\*   "When CAPCON completion (or reserve/enqueue failure) and concurrent IPC reception
\*    interleave, does every request receive only its own reply without wiping the
\*    next request's pending transaction?"
\*
\* Models:
\* - pc_core.c states: IDLE, CLAIMING (CAS ownership), QUEUED, APPLIED, DEFERRED
\* - Split completion commit points: Capture snapshot -> Single-point Release -> Send
\* - Concurrent Request B starting immediately after Request A releases IDLE
\* - Retry ring reservation, WAKE deduplication, fastoff, and still-mode exit

EXTENDS Naturals

CONSTANTS MaxSeq

ASSUME MaxSeq \in Nat /\ MaxSeq >= 2

ReqIds == 1..MaxSeq

VARIABLES
    pending,          \* "IDLE" | "CLAIMING" | "QUEUED" | "APPLIED" | "DEFERRED"
    ctxSeq,           \* shared pc_ctx_t.seq (identifies request/route)
    ctxGen,           \* shared pc_ctx_t.generation
    nextSeq,          \* monotonic request sequence allocator (0..MaxSeq)
    claimingSeq,      \* request seq holding transient CLAIMING ownership (0 if none)
    targetEnabled,    \* 0 or 1
    activeEnabled,    \* 0 or 1
    busy,             \* TRUE if CP capture controller / RAW worker is busy
    ringReserved,     \* TRUE if a retry ring slot is held for the deferred txn
    modeIsStill,      \* TRUE in photo mode, FALSE after mode exit
    capPhase,         \* "IDLE" | "CAPTURED_OK" | "RELEASED_OK" | "CAPTURED_ERR" | "RELEASED_ERR"
    snapSeq,          \* local immutable pc_reply_t.seq captured before release
    snapGen,          \* local generation captured before release
    reqState,         \* [ReqIds -> "NEW" | "INFLIGHT" | "REPLIED_OK" | "REPLIED_ERR"]
    replyCount,       \* [ReqIds -> 0..2]
    lastReplyBad      \* TRUE if a reply was ever sent to a wrong or non-inflight request

vars == <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
          busy, ringReserved, modeIsStill, capPhase, snapSeq, snapGen,
          reqState, replyCount, lastReplyBad>>

TypeOK ==
    /\ pending \in {"IDLE", "CLAIMING", "QUEUED", "APPLIED", "DEFERRED"}
    /\ ctxSeq \in 0..MaxSeq
    /\ ctxGen \in 0..MaxSeq
    /\ nextSeq \in 0..MaxSeq
    /\ claimingSeq \in 0..MaxSeq
    /\ targetEnabled \in {0, 1}
    /\ activeEnabled \in {0, 1}
    /\ busy \in BOOLEAN
    /\ ringReserved \in BOOLEAN
    /\ modeIsStill \in BOOLEAN
    /\ capPhase \in {"IDLE", "CAPTURED_OK", "RELEASED_OK", "CAPTURED_ERR", "RELEASED_ERR"}
    /\ snapSeq \in 0..MaxSeq
    /\ snapGen \in 0..MaxSeq
    /\ reqState \in [ReqIds -> {"NEW", "INFLIGHT", "REPLIED_OK", "REPLIED_ERR"}]
    /\ replyCount \in [ReqIds -> 0..2]
    /\ lastReplyBad \in BOOLEAN

Init ==
    /\ pending = "IDLE"
    /\ ctxSeq = 0
    /\ ctxGen = 0
    /\ nextSeq = 0
    /\ claimingSeq = 0
    /\ targetEnabled = 0
    /\ activeEnabled = 0
    /\ busy = FALSE
    /\ ringReserved = FALSE
    /\ modeIsStill = TRUE
    /\ capPhase = "IDLE"
    /\ snapSeq = 0
    /\ snapGen = 0
    /\ reqState = [s \in ReqIds |-> "NEW"]
    /\ replyCount = [s \in ReqIds |-> 0]
    /\ lastReplyBad = FALSE

\* pc_begin_shooting() step 1: atomic CAS IDLE -> CLAIMING.
\* Allowed as soon as pending = "IDLE", even while previous CAPCON reply is still in RELEASED_*.
BeginClaim(want) ==
    /\ pending = "IDLE"
    /\ nextSeq < MaxSeq
    /\ want \in {0, 1}
    /\ (want = 1 => modeIsStill)
    /\ LET s == nextSeq + 1 IN
        /\ pending' = "CLAIMING"
        /\ nextSeq' = s
        /\ claimingSeq' = s
        /\ targetEnabled' = want
        /\ reqState' = [reqState EXCEPT ![s] = "INFLIGHT"]
        /\ UNCHANGED <<ctxSeq, ctxGen, activeEnabled, busy, ringReserved, modeIsStill,
                       capPhase, snapSeq, snapGen, replyCount, lastReplyBad>>

\* pc_begin_shooting() step 2: write ctx fields and release CLAIMING -> QUEUED.
CommitQueued ==
    /\ pending = "CLAIMING"
    /\ claimingSeq \in ReqIds
    /\ pending' = "QUEUED"
    /\ ctxSeq' = claimingSeq
    /\ ctxGen' = claimingSeq
    /\ claimingSeq' = 0
    /\ UNCHANGED <<nextSeq, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill,
                   capPhase, snapSeq, snapGen, reqState, replyCount, lastReplyBad>>

\* pc_fastoff_eligible(): immediate OK reply without touching pending when fully idle.
FastoffDisable ==
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ ~busy
    /\ ~ringReserved
    /\ nextSeq < MaxSeq
    /\ LET s == nextSeq + 1 IN
        /\ nextSeq' = s
        /\ reqState' = [reqState EXCEPT ![s] = "REPLIED_OK"]
        /\ replyCount' = [replyCount EXCEPT ![s] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, claimingSeq, targetEnabled, activeEnabled,
                       busy, ringReserved, modeIsStill, capPhase, snapSeq, snapGen, lastReplyBad>>

\* pc_event_step() idle path: QUEUED/DEFERRED -> APPLIED.
EventApply ==
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ ~busy
    /\ capPhase = "IDLE"
    /\ activeEnabled' = targetEnabled
    /\ pending' = "APPLIED"
    /\ ringReserved' = FALSE
    /\ UNCHANGED <<ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, busy, modeIsStill,
                   capPhase, snapSeq, snapGen, reqState, replyCount, lastReplyBad>>

\* pc_event_step() busy + pc_mark_deferred(): QUEUED -> DEFERRED, reserves 1 ring slot.
EventDefer ==
    /\ pending = "QUEUED"
    /\ busy
    /\ ~ringReserved
    /\ capPhase = "IDLE"
    /\ pending' = "DEFERRED"
    /\ ringReserved' = TRUE
    /\ UNCHANGED <<ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled, busy,
                   modeIsStill, capPhase, snapSeq, snapGen, reqState, replyCount, lastReplyBad>>

\* Duplicate WAKE while busy and already DEFERRED: dropped without reserving a second slot.
WakeDropWhileBusy ==
    /\ pending = "DEFERRED"
    /\ busy
    /\ ringReserved
    /\ UNCHANGED vars

\* pc_complete_applied() step 1: capture immutable pc_reply_t snapshot while owning APPLIED.
EventDoneCapture ==
    /\ pending = "APPLIED"
    /\ capPhase = "IDLE"
    /\ snapSeq' = ctxSeq
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_OK"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, reqState, replyCount, lastReplyBad>>

\* pc_release_with_reply() step 2 (OK): single CAS commit point APPLIED -> IDLE.
EventDoneRelease ==
    /\ capPhase = "CAPTURED_OK"
    /\ pending = "APPLIED"
    /\ pending' = "IDLE"
    /\ capPhase' = "RELEASED_OK"
    /\ UNCHANGED <<ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, snapSeq, snapGen, reqState, replyCount, lastReplyBad>>

\* send_reply() (OK): send exclusively from immutable snapSeq without reading ctx or writing pending.
EventDoneSend ==
    /\ capPhase = "RELEASED_OK"
    /\ snapSeq \in ReqIds
    /\ LET target == snapSeq IN
        /\ lastReplyBad' = (lastReplyBad \/ (target /= snapSeq) \/ (reqState[target] /= "INFLIGHT"))
        /\ reqState' = [reqState EXCEPT ![target] = "REPLIED_OK"]
        /\ replyCount' = [replyCount EXCEPT ![target] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ capPhase' = "IDLE"
        /\ snapSeq' = 0
        /\ snapGen' = 0
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled,
                       activeEnabled, busy, ringReserved, modeIsStill>>

\* pc_fail_reserve() step 1: capture snapshot and clean activeEnabled while owning QUEUED/DEFERRED.
RingFailCapture ==
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ busy
    /\ capPhase = "IDLE"
    /\ activeEnabled' = IF pending = "DEFERRED" THEN 0 ELSE activeEnabled
    /\ ringReserved' = FALSE
    /\ snapSeq' = ctxSeq
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_ERR"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, busy,
                   modeIsStill, reqState, replyCount, lastReplyBad>>

\* pc_abort_queued() step 1: capture snapshot when native_cp_enqueue fails while owning QUEUED.
EnqueueFailCapture ==
    /\ pending = "QUEUED"
    /\ capPhase = "IDLE"
    /\ snapSeq' = ctxSeq
    /\ snapGen' = ctxGen
    /\ capPhase' = "CAPTURED_ERR"
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, reqState, replyCount, lastReplyBad>>

\* pc_release_with_reply() step 2 (ERR): single CAS commit point QUEUED/DEFERRED -> IDLE.
FailRelease ==
    /\ capPhase = "CAPTURED_ERR"
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ pending' = "IDLE"
    /\ capPhase' = "RELEASED_ERR"
    /\ UNCHANGED <<ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, modeIsStill, snapSeq, snapGen, reqState, replyCount, lastReplyBad>>

\* send_reply() (ERR): send exclusively from immutable snapSeq without writing pending again.
FailSend ==
    /\ capPhase = "RELEASED_ERR"
    /\ snapSeq \in ReqIds
    /\ LET target == snapSeq IN
        /\ lastReplyBad' = (lastReplyBad \/ (target /= snapSeq) \/ (reqState[target] /= "INFLIGHT"))
        /\ reqState' = [reqState EXCEPT ![target] = "REPLIED_ERR"]
        /\ replyCount' = [replyCount EXCEPT ![target] = IF @ < 2 THEN @ + 1 ELSE 2]
        /\ capPhase' = "IDLE"
        /\ snapSeq' = 0
        /\ snapGen' = 0
        /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled,
                       activeEnabled, busy, ringReserved, modeIsStill>>

\* CP capture pipeline starts/finishes active burst (busy toggles).
ToggleBusy ==
    /\ busy' = ~busy
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   ringReserved, modeIsStill, capPhase, snapSeq, snapGen,
                   reqState, replyCount, lastReplyBad>>

\* Leaving still mode requires precapture disabled and idle (enforced by bridge_exit_still).
ExitStillMode ==
    /\ modeIsStill
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ capPhase = "IDLE"
    /\ modeIsStill' = FALSE
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, capPhase, snapSeq, snapGen,
                   reqState, replyCount, lastReplyBad>>

EnterStillMode ==
    /\ ~modeIsStill
    /\ modeIsStill' = TRUE
    /\ UNCHANGED <<pending, ctxSeq, ctxGen, nextSeq, claimingSeq, targetEnabled, activeEnabled,
                   busy, ringReserved, capPhase, snapSeq, snapGen,
                   reqState, replyCount, lastReplyBad>>

Next ==
    \/ \E w \in {0, 1}: BeginClaim(w)
    \/ CommitQueued
    \/ FastoffDisable
    \/ EventApply
    \/ EventDefer
    \/ WakeDropWhileBusy
    \/ EventDoneCapture
    \/ EventDoneRelease
    \/ EventDoneSend
    \/ RingFailCapture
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
    /\ (capPhase /= "IDLE" => (snapSeq \in ReqIds /\ reqState[snapSeq] = "INFLIGHT"))

\* 4. An inflight request not currently in CAPCON's post-release send stage is never wiped from ctx.
NoLostPending ==
    \A s \in ReqIds :
        (reqState[s] = "INFLIGHT" /\ (capPhase = "IDLE" \/ snapSeq /= s)) =>
            \/ (pending = "CLAIMING" /\ claimingSeq = s)
            \/ (pending \in {"QUEUED", "APPLIED", "DEFERRED"} /\ ctxSeq = s)

\* 5. No request ever receives more than one reply.
NoDuplicateReply == \A s \in ReqIds : replyCount[s] <= 1

\* 6. Active/captured transactions always correspond to an inflight request with matching identity.
NoStaleCompletion ==
    /\ (pending \in {"QUEUED", "APPLIED", "DEFERRED"} => (ctxSeq \in ReqIds /\ reqState[ctxSeq] = "INFLIGHT"))
    /\ (capPhase \in {"CAPTURED_OK", "CAPTURED_ERR"} => (snapSeq = ctxSeq /\ snapGen = ctxGen /\ reqState[snapSeq] = "INFLIGHT"))

Spec == Init /\ [][Next]_vars

=============================================================================
