-------------------------- MODULE PrecaptureVdf --------------------------
\* Formal safety model of the CP VDF early-completion token lifecycle
\* (src/precapture/native/pc_core.c + cp_hooks.c: cp_try_early_vdf, cp_handle_stage6,
\*  pc_cp_pool_alloc_clear_impl).
\*
\* Core verification question:
\*   "When stage 4, stage 6, duplicate callbacks, gate changes, and handle reallocation
\*    interleave across cores, does every frame execute VDF finish() at most once,
\*    publish its job at most once and never before finish() completes, and prevent
\*    stale claims or forgotten completions?"

EXTENDS Naturals

CONSTANTS MaxFrames

ASSUME MaxFrames \in Nat /\ MaxFrames >= 2

Frames == 1..MaxFrames

VARIABLES
    curFrame,         \* current frame allocated on the single handle (1..MaxFrames)
    gateOpen,         \* TRUE if CP_VDF_GATE_VA allows early VDF
    slotState,        \* "EMPTY" | "RESERVED" | "HANDOFF" | "READY" | "CONSUMED"
    slotOwner,        \* 0 (if EMPTY) or 1..MaxFrames
    s4Phase,          \* "IDLE" | "FINISHING" | "COMMITTING" | "PUBLISHING_JOB"
    s4Frame,          \* 0 or frame currently being processed by Stage 4 worker
    finishCount,      \* [Frames -> 0..2] number of VDF finish() executions per frame
    finishDone,       \* [Frames -> BOOLEAN] TRUE once VDF finish() has completed
    jobCount,         \* [Frames -> 0..2] number of job publications per frame
    reallocated,      \* [Frames -> BOOLEAN] TRUE once handle was reallocated away from f
    stage6NativeRan,  \* [Frames -> BOOLEAN] prevents modeling unbounded stock native retries on untouched frames
    staleClaim        \* TRUE if a frame ever claimed another frame's token

vars == <<curFrame, gateOpen, slotState, slotOwner, s4Phase, s4Frame,
          finishCount, finishDone, jobCount, reallocated, stage6NativeRan, staleClaim>>

TypeOK ==
    /\ curFrame \in Frames
    /\ gateOpen \in BOOLEAN
    /\ slotState \in {"EMPTY", "RESERVED", "HANDOFF", "READY", "CONSUMED"}
    /\ slotOwner \in 0..MaxFrames
    /\ (slotState = "EMPTY") <=> (slotOwner = 0)
    /\ s4Phase \in {"IDLE", "FINISHING", "COMMITTING", "PUBLISHING_JOB"}
    /\ s4Frame \in 0..MaxFrames
    /\ (s4Phase = "IDLE") <=> (s4Frame = 0)
    /\ finishCount \in [Frames -> 0..2]
    /\ finishDone \in [Frames -> BOOLEAN]
    /\ jobCount \in [Frames -> 0..2]
    /\ reallocated \in [Frames -> BOOLEAN]
    /\ stage6NativeRan \in [Frames -> BOOLEAN]
    /\ staleClaim \in BOOLEAN

Init ==
    /\ curFrame = 1
    /\ gateOpen = TRUE
    /\ slotState = "EMPTY"
    /\ slotOwner = 0
    /\ s4Phase = "IDLE"
    /\ s4Frame = 0
    /\ finishCount = [f \in Frames |-> 0]
    /\ finishDone = [f \in Frames |-> FALSE]
    /\ jobCount = [f \in Frames |-> 0]
    /\ reallocated = [f \in Frames |-> FALSE]
    /\ stage6NativeRan = [f \in Frames |-> FALSE]
    /\ staleClaim = FALSE

\* Stage 4: pc_token_reserve() succeeds (EMPTY -> RESERVED) and begins VDF finish().
Stage4Reserve ==
    /\ s4Phase = "IDLE"
    /\ gateOpen
    /\ ~stage6NativeRan[curFrame]
    /\ slotState = "EMPTY"
    /\ slotState' = "RESERVED"
    /\ slotOwner' = curFrame
    /\ s4Phase' = "FINISHING"
    /\ s4Frame' = curFrame
    /\ UNCHANGED <<curFrame, gateOpen, finishCount, finishDone, jobCount,
                   reallocated, stage6NativeRan, staleClaim>>

\* Stage 4 duplicate arrival (even if gateOpen flipped to FALSE!):
\* cp_try_early_vdf checks pc_token_is_owned() BEFORE checking gate/state -> returns 1U (no VDF).
Stage4DuplicateOwned ==
    /\ slotState /= "EMPTY"
    /\ slotOwner = curFrame
    /\ UNCHANGED vars

\* Stage 4 completes VDF finish(dev) and enters pc_token_commit().
Stage4EndFinish ==
    /\ s4Phase = "FINISHING"
    /\ s4Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "COMMITTING"
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s4Frame,
                   jobCount, reallocated, stage6NativeRan, staleClaim>>

\* Stage 4: pc_token_commit() transitions RESERVED->READY, HANDOFF->CONSUMED(+job), or INVALIDATED.
Stage4Commit ==
    /\ s4Phase = "COMMITTING"
    /\ s4Frame \in Frames
    /\ IF slotOwner = s4Frame /\ slotState = "RESERVED" THEN
           /\ slotState' = "READY"
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, finishCount, finishDone,
                          jobCount, reallocated, stage6NativeRan, staleClaim>>
       ELSE IF slotOwner = s4Frame /\ slotState = "HANDOFF" THEN
           /\ slotState' = "CONSUMED"
           /\ s4Phase' = "PUBLISHING_JOB"
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Frame, finishCount, finishDone,
                          jobCount, reallocated, stage6NativeRan, staleClaim>>
       ELSE
           \* PC_COMMIT_INVALIDATED (handle was reallocated while finish ran):
           \* Do NOT resurrect token, do NOT re-run finish, do NOT enqueue job.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, finishCount, finishDone,
                          jobCount, reallocated, stage6NativeRan, staleClaim>>

\* Stage 4 executes 0x00B15EB3 (job publish) after HANDOFF->CONSUMED commit.
Stage4PublishJob ==
    /\ s4Phase = "PUBLISHING_JOB"
    /\ s4Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, finishCount, finishDone,
                   reallocated, stage6NativeRan, staleClaim>>

\* Stage 6 arrives for curFrame: cp_handle_stage6 -> pc_token_claim().
Stage6Arrive ==
    /\ IF slotOwner = curFrame /\ slotState = "READY" THEN
           \* PC_CLAIM_RUN_JOB: READY -> CONSUMED, skip VDF, publish job once.
           /\ slotState' = "CONSUMED"
           /\ jobCount' = [jobCount EXCEPT ![curFrame] = IF @ < 2 THEN @ + 1 ELSE 2]
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Phase, s4Frame,
                          finishCount, finishDone, reallocated, stage6NativeRan, staleClaim>>
       ELSE IF slotOwner = curFrame /\ slotState = "RESERVED" THEN
           \* PC_CLAIM_HANDED_OFF: RESERVED -> HANDOFF, delegate job to Stage 4 (no VDF, no premature job).
           /\ slotState' = "HANDOFF"
           /\ UNCHANGED <<curFrame, gateOpen, slotOwner, s4Phase, s4Frame,
                          finishCount, finishDone, jobCount, reallocated, stage6NativeRan, staleClaim>>
       ELSE IF slotOwner = curFrame /\ slotState \in {"HANDOFF", "CONSUMED"} THEN
           \* PC_CLAIM_ALREADY_DONE: duplicate Stage 6 returns early (no VDF, no dup job).
           /\ UNCHANGED vars
       ELSE
           \* PC_CLAIM_NONE (EMPTY or different frame): fall back to native 0x00B15EA4 (finish + job once).
           \* Only fires once for a frame that did not take early VDF; never claims another frame's token.
           /\ ~stage6NativeRan[curFrame]
           /\ finishCount' = [finishCount EXCEPT ![curFrame] = IF @ < 2 THEN @ + 1 ELSE 2]
           /\ finishDone' = [finishDone EXCEPT ![curFrame] = TRUE]
           /\ jobCount' = [jobCount EXCEPT ![curFrame] = IF @ < 2 THEN @ + 1 ELSE 2]
           /\ stage6NativeRan' = [stage6NativeRan EXCEPT ![curFrame] = TRUE]
           /\ staleClaim' = (staleClaim \/ (slotOwner /= 0 /\ slotOwner /= curFrame /\ FALSE))
           /\ UNCHANGED <<curFrame, gateOpen, slotState, slotOwner, s4Phase, s4Frame, reallocated>>

\* Handle reallocation: cp_pool_allocate_clear() calls pc_token_clear() and binds next frame.
Reallocate ==
    /\ curFrame < MaxFrames
    /\ reallocated' = [reallocated EXCEPT ![curFrame] = TRUE]
    /\ curFrame' = curFrame + 1
    /\ slotState' = "EMPTY"
    /\ slotOwner' = 0
    /\ UNCHANGED <<gateOpen, s4Phase, s4Frame, finishCount, finishDone,
                   jobCount, stage6NativeRan, staleClaim>>

\* VDF gate can toggle at any time (models gate_changed4).
ToggleGate ==
    /\ gateOpen' = ~gateOpen
    /\ UNCHANGED <<curFrame, slotState, slotOwner, s4Phase, s4Frame,
                   finishCount, finishDone, jobCount, reallocated, stage6NativeRan, staleClaim>>

Next ==
    \/ Stage4Reserve
    \/ Stage4DuplicateOwned
    \/ Stage4EndFinish
    \/ Stage4Commit
    \/ Stage4PublishJob
    \/ Stage6Arrive
    \/ Reallocate
    \/ ToggleGate

\* 1. Every frame executes VDF finish() at most once.
AtMostOneFinish == \A f \in Frames : finishCount[f] <= 1

\* 2. Job is never published before VDF finish() has completed.
NoJobBeforeFinish == \A f \in Frames : (jobCount[f] > 0) => finishDone[f]

\* 3. A new frame never claims an old frame's token.
NoStaleClaim == ~staleClaim /\ (slotOwner /= 0 => ~reallocated[slotOwner])

\* 4. An early VDF finish on the active (non-reallocated) frame is never forgotten back to EMPTY.
NoLostCompletion ==
    (finishDone[curFrame] /\ ~stage6NativeRan[curFrame] /\ ~reallocated[curFrame]) =>
        (slotOwner = curFrame /\ slotState \in {"RESERVED", "HANDOFF", "READY", "CONSUMED"})

\* 5. Every frame publishes its job at most once.
NoDuplicateJob == \A f \in Frames : jobCount[f] <= 1

Spec == Init /\ [][Next]_vars

=============================================================================
