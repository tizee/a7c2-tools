---------------------------- MODULE Precapture ----------------------------
\* Formal safety model of the AP <-> CP precapture IPC & CAPCON transaction protocol.
\* Models pc_core.c states (IDLE, QUEUED, APPLIED, DEFERRED), retry ring reservation,
\* WAKE deduplication, fastoff, and still-mode exit.

EXTENDS Naturals

CONSTANTS MaxSeq

VARIABLES
    pending,          \* "IDLE" | "QUEUED" | "APPLIED" | "DEFERRED"
    gen,              \* transaction generation counter
    seq,              \* current IPC sequence number
    targetEnabled,    \* 0 or 1
    activeEnabled,    \* 0 or 1
    busy,             \* TRUE if CP capture controller / RAW worker is busy
    ringReserved,     \* TRUE if a retry ring slot is held for the deferred txn
    inflightReply,    \* "NONE" | "OK" | "ERR"
    modeIsStill       \* TRUE in photo mode, FALSE after mode exit

vars == <<pending, gen, seq, targetEnabled, activeEnabled, busy, ringReserved, inflightReply, modeIsStill>>

TypeOK ==
    /\ pending \in {"IDLE", "QUEUED", "APPLIED", "DEFERRED"}
    /\ gen \in 0..(MaxSeq + 2)
    /\ seq \in 0..MaxSeq
    /\ targetEnabled \in {0, 1}
    /\ activeEnabled \in {0, 1}
    /\ busy \in BOOLEAN
    /\ ringReserved \in BOOLEAN
    /\ inflightReply \in {"NONE", "OK", "ERR"}
    /\ modeIsStill \in BOOLEAN

Init ==
    /\ pending = "IDLE"
    /\ gen = 0
    /\ seq = 0
    /\ targetEnabled = 0
    /\ activeEnabled = 0
    /\ busy = FALSE
    /\ ringReserved = FALSE
    /\ inflightReply = "NONE"
    /\ modeIsStill = TRUE

\* AP sends 0x4173 shooting request (only while previous reply consumed).
SendShooting(want) ==
    /\ inflightReply = "NONE"
    /\ pending = "IDLE"
    /\ seq < MaxSeq
    /\ want \in {0, 1}
    /\ (want = 1 => modeIsStill)
    /\ pending' = "QUEUED"
    /\ seq' = seq + 1
    /\ gen' = gen + 1
    /\ targetEnabled' = want
    /\ UNCHANGED <<activeEnabled, busy, ringReserved, inflightReply, modeIsStill>>

\* Fastoff path: only when IDLE, activeEnabled=0, not busy, and disable requested.
FastoffDisable ==
    /\ inflightReply = "NONE"
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ ~busy
    /\ ~ringReserved
    /\ inflightReply' = "OK"
    /\ UNCHANGED <<pending, gen, seq, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill>>

\* Native enqueue failure rolls back QUEUED -> IDLE and replies ERR.
EnqueueFail ==
    /\ pending = "QUEUED"
    /\ pending' = "IDLE"
    /\ inflightReply' = "ERR"
    /\ UNCHANGED <<gen, seq, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill>>

\* CAPCON event arrives while CP is idle: QUEUED/DEFERRED -> APPLIED.
EventApply ==
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ ~busy
    /\ activeEnabled' = targetEnabled
    /\ pending' = "APPLIED"
    /\ ringReserved' = FALSE
    /\ UNCHANGED <<gen, seq, targetEnabled, busy, inflightReply, modeIsStill>>

\* CAPCON event arrives while CP is busy: QUEUED -> DEFERRED and reserves 1 ring slot.
EventDefer ==
    /\ pending = "QUEUED"
    /\ busy
    /\ ~ringReserved
    /\ pending' = "DEFERRED"
    /\ ringReserved' = TRUE
    /\ UNCHANGED <<gen, seq, targetEnabled, activeEnabled, busy, inflightReply, modeIsStill>>

\* Duplicate WAKE arrives while still busy: dropped without reserving a second slot.
WakeDropWhileBusy ==
    /\ pending = "DEFERRED"
    /\ busy
    /\ ringReserved
    /\ UNCHANGED vars

\* Ring reservation fails on busy path: reply ERR and clear activeEnabled if deferred.
RingFail ==
    /\ pending \in {"QUEUED", "DEFERRED"}
    /\ busy
    /\ activeEnabled' = IF pending = "DEFERRED" THEN 0 ELSE activeEnabled
    /\ pending' = "IDLE"
    /\ ringReserved' = FALSE
    /\ inflightReply' = "ERR"
    /\ UNCHANGED <<gen, seq, targetEnabled, busy, modeIsStill>>

\* Event completion handler clears pending -> IDLE and replies OK.
EventDone ==
    /\ pending = "APPLIED"
    /\ pending' = "IDLE"
    /\ inflightReply' = "OK"
    /\ UNCHANGED <<gen, seq, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill>>

\* AP consumes reply.
ConsumeReply ==
    /\ inflightReply /= "NONE"
    /\ inflightReply' = "NONE"
    /\ UNCHANGED <<pending, gen, seq, targetEnabled, activeEnabled, busy, ringReserved, modeIsStill>>

\* CP capture pipeline starts/finishes active burst (busy toggles).
ToggleBusy ==
    /\ busy' = ~busy
    /\ UNCHANGED <<pending, gen, seq, targetEnabled, activeEnabled, ringReserved, inflightReply, modeIsStill>>

\* Leaving still mode requires precapture disabled (enforced by bridge_exit_still).
ExitStillMode ==
    /\ modeIsStill
    /\ pending = "IDLE"
    /\ activeEnabled = 0
    /\ inflightReply = "NONE"
    /\ modeIsStill' = FALSE
    /\ UNCHANGED <<pending, gen, seq, targetEnabled, activeEnabled, busy, ringReserved, inflightReply>>

EnterStillMode ==
    /\ ~modeIsStill
    /\ modeIsStill' = TRUE
    /\ UNCHANGED <<pending, gen, seq, targetEnabled, activeEnabled, busy, ringReserved, inflightReply>>

Next ==
    \/ \E w \in {0, 1}: SendShooting(w)
    \/ FastoffDisable
    \/ EnqueueFail
    \/ EventApply
    \/ EventDefer
    \/ WakeDropWhileBusy
    \/ RingFail
    \/ EventDone
    \/ ConsumeReply
    \/ ToggleBusy
    \/ ExitStillMode
    \/ EnterStillMode

\* Core safety invariants:
\* 1. Ring reservation is held iff transaction is DEFERRED.
RingMatchesDeferred == ringReserved <=> (pending = "DEFERRED")
\* 2. Precapture is never active outside still mode.
NeverActiveOutsideStill == (~modeIsStill) => (activeEnabled = 0)
\* 3. No reply is produced while a transaction is still pending.
NoReplyWhilePending == (pending /= "IDLE") => (inflightReply = "NONE")

Spec == Init /\ [][Next]_vars

=============================================================================
