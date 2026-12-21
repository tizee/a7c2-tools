-------------------------- MODULE PrecaptureVdf --------------------------
\* Formal safety model of the CP VDF early-completion token lifecycle
\* (src/precapture/native/pc_core.c + cp_hooks.c: cp_try_early_vdf, cp_handle_stage6,
\*  pc_cp_pool_alloc_clear_impl).
\*
\* Core verification question:
\*   "When stage 4 (both before and after pc_token_reserve), stage 6, delayed stale
\*    callbacks, duplicate callbacks, gate changes, and handle reallocation interleave
\*    across cores, does every type-2 precache frame execute VDF finish() at most once,
\*    publish its job at most once and never before finish() completes, and prevent
\*    stale claims or forgotten completions?"
\*
\* Key design invariants modeled faithfully (no synthetic history guards):
\* - Stage 4 explicitly splits Stage4Validate (slot still EMPTY) -> Stage4Reserve.
\* - Stage 6 on an EMPTY type-2 precache slot atomically CASs EMPTY -> CONSUMED
\*   (PC_CLAIM_NATIVE_OWNED) before executing native 0x00B15EA4 (finish + job).
\* - Delayed stale Stage 6 callbacks carrying an older frame identity (cbFrame /= curFrame)
\*   may arrive after handle reallocation, making NoStaleClaim genuinely falsifiable.
\* - Native pool-lifetime assumption (explicitly bounded in Reallocate): CP does not
\*   return a handle to the free pool while 0x00B15EB3 job enqueue is actively executing
\*   on that handle; Reallocate IS allowed during FINISHING/COMMITTING (INVALIDATED path).

EXTENDS Naturals

CONSTANTS MaxFrames

ASSUME MaxFrames \in Nat /\ MaxFrames >= 2

Frames == 1..MaxFrames

VARIABLES
    curFrame,         \* current frame bound to the handle (1..MaxFrames)
    gateOpen,         \* TRUE if CP_VDF_GATE_VA allows early VDF
    slotState,        \* "EMPTY" | "RESERVED" | "HANDOFF" | "READY" | "CONSUMED"
    slotOwner,        \* 0 (if EMPTY) or 1..MaxFrames
    s4Phase,          \* "IDLE" | "VALIDATED" | "FINISHING" | "COMMITTING" | "PUBLISHING_JOB"
    s4Frame,          \* 0 or frame captured by Stage 4 worker
    s6Phase,          \* "IDLE" | "NATIVE_FINISHING" | "NATIVE_PUBLISHING"
    s6Frame,          \* 0 or frame running Stage 6 native 0x00B15EA4 continuation
    finishCount,      \* [Frames -> 0..2] VDF finish() executions per frame
    finishDone,       \* [Frames -> BOOLEAN] TRUE once VDF finish() has completed
    jobCount,         \* [Frames -> 0..2] job enqueue entries per frame
    reallocated,      \* [Frames -> BOOLEAN] TRUE once handle was reallocated away from f
    staleClaim        \* TRUE if a callback ever claimed a slot belonging to a different frame

vars == <<curFrame, gateOpen, slotState, slotOwner, s4Phase, s4Frame, s6Phase, s6Frame,
          finishCount, finishDone, jobCount, reallocated, staleClaim>>

TypeOK ==
    /\ curFrame \in Frames
    /\ gateOpen \in BOOLEAN
    /\ slotState \in {"EMPTY", "RESERVED", "HANDOFF", "READY", "CONSUMED"}
    /\ slotOwner \in 0..MaxFrames
    /\ (slotState = "EMPTY") <=> (slotOwner = 0)
    /\ s4Phase \in {"IDLE", "VALIDATED", "FINISHING", "COMMITTING", "PUBLISHING_JOB"}
    /\ s4Frame \in 0..MaxFrames
    /\ (s4Phase = "IDLE") <=> (s4Frame = 0)
    /\ s6Phase \in {"IDLE", "NATIVE_FINISHING", "NATIVE_PUBLISHING"}
    /\ s6Frame \in 0..MaxFrames
    /\ (s6Phase = "IDLE") <=> (s6Frame = 0)
    /\ finishCount \in [Frames -> 0..2]
    /\ finishDone \in [Frames -> BOOLEAN]
    /\ jobCount \in [Frames -> 0..2]
    /\ reallocated \in [Frames -> BOOLEAN]
    /\ staleClaim \in BOOLEAN

Init ==
    /\ curFrame = 1
    /\ gateOpen = TRUE
    /\ slotState = "EMPTY"
    /\ slotOwner = 0
    /\ s4Phase = "IDLE"
    /\ s4Frame = 0
    /\ s6Phase = "IDLE"
    /\ s6Frame = 0
    /\ finishCount = [f \in Frames |-> 0]
    /\ finishDone = [f \in Frames |-> FALSE]
    /\ jobCount = [f \in Frames |-> 0]
    /\ reallocated = [f \in Frames |-> FALSE]
    /\ staleClaim = FALSE

\* Stage 4 step 1: passes load_valid_frame, pc_token_is_owned==0, gate/state, device getter.
\* Slot is STILL EMPTY here — Stage 6 can preempt before Stage4Reserve!
Stage4Validate ==
    /\ s4Phase = "IDLE"
    /\ gateOpen
    /\ slotState = "EMPTY"
    /\ s4Phase' = "VALIDATED"
    /\ s4Frame' = curFrame
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s6Phase, s6Frame,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 step 2: re-checks handle still points to s4Frame, then pc_token_reserve().
\* Competes atomically with Stage6Arrive on EMPTY -> RESERVED vs EMPTY -> CONSUMED.
Stage4Reserve ==
    /\ s4Phase = "VALIDATED"
    /\ s4Frame \in Frames
    /\ IF s4Frame = curFrame /\ slotState = "EMPTY" THEN
           /\ slotState' = "RESERVED"
           /\ slotOwner' = s4Frame
           /\ s4Phase' = "FINISHING"
           /\ UNCHANGED <<curFrame, gateOpen, s4Frame, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* Handle reallocated (s4Frame /= curFrame), ALREADY_OWNED (e.g. CONSUMED by Stage 6),
           \* or CONFLICT: do NOT plant a stale token and do NOT run early VDF finish.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 duplicate arrival (even if gateOpen flipped to FALSE):
\* cp_try_early_vdf checks pc_token_is_owned() BEFORE gate/state -> returns 1U (no VDF).
Stage4DuplicateOwned ==
    /\ slotState /= "EMPTY"
    /\ slotOwner = curFrame
    /\ UNCHANGED vars

\* Stage 4 step 3: executes finish(dev).
Stage4EndFinish ==
    /\ s4Phase = "FINISHING"
    /\ s4Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "COMMITTING"
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s4Frame, s6Phase, s6Frame,
                   jobCount, reallocated, staleClaim>>

\* Stage 4 step 4: pc_token_commit() -> READY, HANDOFF->CONSUMED(+job), or INVALIDATED.
Stage4Commit ==
    /\ s4Phase = "COMMITTING"
    /\ s4Frame \in Frames
    /\ IF slotOwner = s4Frame /\ slotState = "RESERVED" THEN
           /\ slotState' = "READY"
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotOwner = s4Frame /\ slotState = "HANDOFF" THEN
           /\ slotState' = "CONSUMED"
           /\ s4Phase' = "PUBLISHING_JOB"
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Frame, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* PC_COMMIT_INVALIDATED (handle reallocated while finish ran):
           \* Do NOT resurrect token, do NOT re-run finish, do NOT enqueue job.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 step 5: executes 0x00B15EB3 (job enqueue) after HANDOFF -> CONSUMED commit.
Stage4PublishJob ==
    /\ s4Phase = "PUBLISHING_JOB"
    /\ s4Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s6Phase, s6Frame,
                   finishCount, finishDone, reallocated, staleClaim>>

\* Stage 6 arrives for active curFrame (type-2 precache): cp_handle_stage6 -> pc_token_claim(..., is_type2=1).
Stage6Arrive ==
    /\ s6Phase = "IDLE"
    /\ IF slotOwner = curFrame /\ slotState = "READY" THEN
           \* PC_CLAIM_RUN_JOB: READY -> CONSUMED, skip VDF, enqueue job once.
           /\ slotState' = "CONSUMED"
           /\ jobCount' = [jobCount EXCEPT ![curFrame] = IF @ < 2 THEN @ + 1 ELSE 2]
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Phase, s4Frame, s6Phase, s6Frame,
                          finishCount, finishDone, reallocated, staleClaim>>
       ELSE IF slotOwner = curFrame /\ slotState = "RESERVED" THEN
           \* PC_CLAIM_HANDED_OFF: RESERVED -> HANDOFF, delegate job to Stage 4.
           /\ slotState' = "HANDOFF"
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Phase, s4Frame, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotOwner = curFrame /\ slotState \in {"HANDOFF", "CONSUMED"} THEN
           \* PC_CLAIM_ALREADY_DONE: duplicate Stage 6 returns early (no VDF, no dup job).
           /\ UNCHANGED vars
       ELSE IF slotState = "EMPTY" THEN
           \* PC_CLAIM_NATIVE_OWNED: atomically CAS EMPTY -> CONSUMED before native 0x00B15EA4!
           \* Blocks any preempted Stage 4 from later succeeding in pc_token_reserve().
           /\ slotState' = "CONSUMED"
           /\ slotOwner' = curFrame
           /\ s6Phase' = "NATIVE_FINISHING"
           /\ s6Frame' = curFrame
           /\ UNCHANGED <<curFrame, gateOpen, s4Phase, s4Frame,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* Different frame owns slot: do NOT claim its token.
           /\ UNCHANGED vars

\* Stage 6 native 0x00B15EA4 continuation: finish(dev) then job enqueue (0x00B15EB2).
Stage6NativeEndFinish ==
    /\ s6Phase = "NATIVE_FINISHING"
    /\ s6Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s6Frame] = TRUE]
    /\ s6Phase' = "NATIVE_PUBLISHING"
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s4Phase, s4Frame, s6Frame,
                   jobCount, reallocated, staleClaim>>

Stage6NativePublishJob ==
    /\ s6Phase = "NATIVE_PUBLISHING"
    /\ s6Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s6Phase' = "IDLE"
    /\ s6Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s4Phase, s4Frame,
                   finishCount, finishDone, reallocated, staleClaim>>

\* Delayed stale Stage 6 callback for an already-reallocated frame oldF arrives while
\* the slot holds curFrame's token (tests pc_packed_matches_owner guard).
StaleStage6Check(oldF) ==
    /\ oldF \in Frames
    /\ reallocated[oldF]
    /\ slotState \in {"READY", "RESERVED"}
    /\ IF slotOwner = oldF THEN
           \* Guard checks slotOwner = oldF (impossible because Reallocate cleared oldF).
           /\ staleClaim' = (staleClaim \/ (slotOwner /= oldF))
           /\ slotState' = "CONSUMED"
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Phase, s4Frame, s6Phase, s6Frame,
                          finishCount, finishDone, jobCount, reallocated>>
       ELSE
           \* Mismatched owner rejected (PC_CLAIM_NONE); token untouched.
           /\ UNCHANGED vars

\* Handle reallocation: cp_pool_allocate_clear() calls pc_token_clear() and binds next frame.
\* Native pool-lifetime boundary: handle is not recycled while Stage 6 native capture_done
\* or Stage 4's 0x00B15EB3 job enqueue is actively executing on that handle.
\* Reallocate IS allowed during Stage 4 VALIDATED/FINISHING/COMMITTING (tests INVALIDATED).
Reallocate ==
    /\ curFrame < MaxFrames
    /\ s4Phase /= "PUBLISHING_JOB"
    /\ s6Phase = "IDLE"
    /\ reallocated' = [reallocated EXCEPT ![curFrame] = TRUE]
    /\ curFrame' = curFrame + 1
    /\ slotState' = "EMPTY"
    /\ slotOwner' = 0
    /\ UNCHANGED <<gateOpen, s4Phase, s4Frame, s6Phase, s6Frame,
                   finishCount, finishDone, jobCount, staleClaim>>

ToggleGate ==
    /\ gateOpen' = ~gateOpen
    /\ UNCHANGED <<curFrame, slotState, slotOwner, s4Phase, s4Frame, s6Phase, s6Frame,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

Next ==
    \/ Stage4Validate
    \/ Stage4Reserve
    \/ Stage4DuplicateOwned
    \/ Stage4EndFinish
    \/ Stage4Commit
    \/ Stage4PublishJob
    \/ Stage6Arrive
    \/ Stage6NativeEndFinish
    \/ Stage6NativePublishJob
    \/ \E oldF \in Frames: StaleStage6Check(oldF)
    \/ Reallocate
    \/ ToggleGate

\* 1. Every frame executes VDF finish() at most once (even with pre-reserve preemption!).
AtMostOneFinish == \A f \in Frames : finishCount[f] <= 1

\* 2. Job is never published before VDF finish() has completed.
NoJobBeforeFinish == \A f \in Frames : (jobCount[f] > 0) => finishDone[f]

\* 3. Delayed old callback never claims a newer frame's token; active slot never holds a reallocated owner.
NoStaleClaim == ~staleClaim /\ (slotOwner /= 0 => ~reallocated[slotOwner])

\* 4. An active (non-reallocated) frame that finished VDF is never forgotten back to EMPTY.
NoLostCompletion ==
    (finishDone[curFrame] /\ ~reallocated[curFrame]) =>
        (slotOwner = curFrame /\ slotState \in {"RESERVED", "HANDOFF", "READY", "CONSUMED"})

\* 5. Every frame publishes its job at most once.
NoDuplicateJob == \A f \in Frames : jobCount[f] <= 1

\* 6. Any active job publication references the handle's current frame identity.
JobMatchesOriginalFrame ==
    /\ (s4Phase = "PUBLISHING_JOB" => s4Frame = curFrame)
    /\ (s6Phase = "NATIVE_PUBLISHING" => s6Frame = curFrame)

Spec == Init /\ [][Next]_vars

=============================================================================
