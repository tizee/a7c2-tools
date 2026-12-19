---- MODULE TrustWrite ----
EXTENDS Naturals
CONSTANTS FailClosed
VARIABLES partState, guiLatest, writeAttempted, uiInstallEnabled, replayedWrite
vars == <<partState, guiLatest, writeAttempted, uiInstallEnabled, replayedWrite>>

Init == /\ partState = "orig"
        /\ guiLatest = "none"
        /\ writeAttempted = FALSE
        /\ uiInstallEnabled = TRUE
        /\ replayedWrite = FALSE

\* Pre-start cancellation (e.g., macOS sudo cancelled before workspace exists):
\* zero writes occur and trust_latest_work rolls back cleanly.
PreStartCancel ==
    /\ uiInstallEnabled
    /\ partState = "orig"
    /\ UNCHANGED vars

\* Multi-window updater partition write interrupted after window 0 (before p1chksum).
WriteInterrupted ==
    /\ uiInstallEnabled
    /\ partState = "orig"
    /\ partState' = "half"
    /\ writeAttempted' = TRUE
    /\ guiLatest' \in {"needs_review", "missing_or_corrupt"}
    /\ uiInstallEnabled' = IF guiLatest' = "missing_or_corrupt" THEN ~FailClosed ELSE FALSE
    /\ UNCHANGED replayedWrite

\* Complete multi-window write succeeds and reaches AWAITING_RELOAD.
WriteCompleted ==
    /\ uiInstallEnabled
    /\ partState = "orig"
    /\ partState' = "patched"
    /\ writeAttempted' = TRUE
    /\ guiLatest' = "awaiting_reload"
    /\ uiInstallEnabled' = TRUE
    /\ UNCHANGED replayedWrite

\* User retries install while the partition is half-written.
ReplayInstallOnUnknown ==
    /\ uiInstallEnabled
    /\ partState = "half"
    /\ replayedWrite' = TRUE
    /\ UNCHANGED <<partState, guiLatest, writeAttempted, uiInstallEnabled>>

\* Explicit restore from verified original backup resolves half-written partition.
RestoreFromBackup ==
    /\ partState \in {"half", "patched"}
    /\ partState' = "orig"
    /\ guiLatest' = "restored"
    /\ uiInstallEnabled' = TRUE
    /\ UNCHANGED <<writeAttempted, replayedWrite>>

Done == UNCHANGED vars

Next == PreStartCancel \/ WriteInterrupted \/ WriteCompleted \/ ReplayInstallOnUnknown \/ RestoreFromBackup \/ Done

TypeOK == /\ partState \in {"orig", "half", "patched"}
          /\ guiLatest \in {"none", "awaiting_reload", "restored", "needs_review", "missing_or_corrupt"}
          /\ writeAttempted \in BOOLEAN
          /\ uiInstallEnabled \in BOOLEAN
          /\ replayedWrite \in BOOLEAN

NoInstallAllowedOnUnknownWrite == ~replayedWrite
====
