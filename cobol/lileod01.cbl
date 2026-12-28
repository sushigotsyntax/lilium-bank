       >>SOURCE FREE
*>****************************************************************
*> LILEOD01 - Lilium Bank end-of-day batch (LIL-FR-31)
*>
*> Fictional bank, synthetic data only. Code MIT (c) 2026
*> Manvi Singh; the Lilium Bank name/logo/artwork are all
*> rights reserved.
*>
*> Legacy-style batch step in the spirit of core-banking EOD:
*> the Python core writes a fixed-width extract, this program
*> computes the day's postings and a trial-balance report, and
*> the Python core imports the postings file as balanced
*> journal entries. This program never touches the database.
*>
*> File contract (all records 80 bytes, line sequential;
*> full layout in cobol/README.md and docs/eod-batch.md):
*>   Input   header  H + date/rate/fee/month-end/contra accts
*>           account A + id/type/status/signed balance/overdraft
*>           trailer T + account count + signed balance sum
*>   Output  posting   P + date/account/contra/kind/amount
*>           exception X + date/account/kind/reason/amount
*>           trailer   T + counts and interest/fee totals
*>   Report  human-readable lines incl. trial-balance check.
*>
*> Business rules (mirrored exactly by the labelled Python
*> simulation in src/lilium_bank/eod_batch.py):
*>   Interest: savings accounts (type S, open or frozen) with a
*>     positive balance earn one day of interest at the header
*>     rate: balance * rate-bps / 10000 / 365 (ACT/365),
*>     rounded half-up to whole minor units. Sub-cent results
*>     round to zero and post nothing; no fractional accrual
*>     is carried forward (documented simplification).
*>   Fee: on a month-end business date only, current accounts
*>     (type C) are charged the header monthly fee. A frozen
*>     account is skipped (reason FROZEN); an account whose
*>     balance + overdraft limit is below the fee is skipped
*>     in full (reason AM04) - never a partial fee, never a
*>     fee-driven negative balance beyond the arranged limit.
*>   Every P record is one balanced pair: the Python importer
*>     posts customer +/- amount against the contra account
*>     -/+ amount, so the batch cannot unbalance the ledger.
*>
*> File paths come from the environment so the caller owns
*> the working directory:
*>   LILIUM_EOD_INPUT    (default eod-input.dat)
*>   LILIUM_EOD_POSTINGS (default eod-postings.dat)
*>   LILIUM_EOD_REPORT   (default eod-report.txt)
*> Return code 0 = postings safe to import; 8 = input trailer
*> mismatch or file error, importer must refuse the file.
*>****************************************************************
IDENTIFICATION DIVISION.
PROGRAM-ID. LILEOD01.
AUTHOR. MANVI SINGH.

ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT EOD-INPUT ASSIGN TO WS-INPUT-PATH
        ORGANIZATION IS LINE SEQUENTIAL
        FILE STATUS IS WS-IN-STATUS.
    SELECT EOD-POSTINGS ASSIGN TO WS-POSTINGS-PATH
        ORGANIZATION IS LINE SEQUENTIAL
        FILE STATUS IS WS-OUT-STATUS.
    SELECT EOD-REPORT ASSIGN TO WS-REPORT-PATH
        ORGANIZATION IS LINE SEQUENTIAL
        FILE STATUS IS WS-RPT-STATUS.

DATA DIVISION.
FILE SECTION.
FD EOD-INPUT.
01 IN-REC                       PIC X(80).
01 IN-HEADER REDEFINES IN-REC.
    05 FILLER                   PIC X.
    05 IN-H-DATE                PIC 9(8).
    05 IN-H-RATE-BPS            PIC 9(5).
    05 IN-H-FEE-MINOR           PIC 9(9).
    05 IN-H-MONTH-END           PIC X.
    05 IN-H-INT-EXP-ACCT        PIC 9(10).
    05 IN-H-FEE-INC-ACCT        PIC 9(10).
    05 FILLER                   PIC X(36).
01 IN-ACCOUNT REDEFINES IN-REC.
    05 FILLER                   PIC X.
    05 IN-A-ACCT-ID             PIC 9(10).
    05 IN-A-TYPE                PIC X.
    05 IN-A-STATUS              PIC X.
    05 IN-A-BAL-SIGN            PIC X.
    05 IN-A-BAL-ABS             PIC 9(12).
    05 IN-A-OVERDRAFT           PIC 9(12).
    05 IN-A-ACCT-NUMBER         PIC X(16).
    05 FILLER                   PIC X(26).
01 IN-TRAILER REDEFINES IN-REC.
    05 FILLER                   PIC X.
    05 IN-T-COUNT               PIC 9(10).
    05 IN-T-SUM-SIGN            PIC X.
    05 IN-T-SUM-ABS             PIC 9(12).
    05 FILLER                   PIC X(56).

FD EOD-POSTINGS.
01 OUT-REC                      PIC X(80).
01 OUT-POSTING REDEFINES OUT-REC.
    05 OUT-P-TYPE               PIC X.
    05 OUT-P-DATE               PIC 9(8).
    05 OUT-P-ACCT-ID            PIC 9(10).
    05 OUT-P-CONTRA-ID          PIC 9(10).
    05 OUT-P-KIND               PIC X.
    05 OUT-P-AMOUNT             PIC 9(12).
    05 OUT-P-ACCT-NUMBER        PIC X(16).
    05 FILLER                   PIC X(22).
01 OUT-EXCEPTION REDEFINES OUT-REC.
    05 OUT-X-TYPE               PIC X.
    05 OUT-X-DATE               PIC 9(8).
    05 OUT-X-ACCT-ID            PIC 9(10).
    05 OUT-X-KIND               PIC X.
    05 OUT-X-REASON             PIC X(8).
    05 OUT-X-AMOUNT             PIC 9(12).
    05 OUT-X-ACCT-NUMBER        PIC X(16).
    05 FILLER                   PIC X(24).
01 OUT-TRAILER REDEFINES OUT-REC.
    05 OUT-T-TYPE               PIC X.
    05 OUT-T-COUNT              PIC 9(10).
    05 OUT-T-INT-TOTAL          PIC 9(12).
    05 OUT-T-FEE-TOTAL          PIC 9(12).
    05 OUT-T-SKIPPED            PIC 9(10).
    05 FILLER                   PIC X(35).

FD EOD-REPORT.
01 RPT-REC                      PIC X(100).

WORKING-STORAGE SECTION.
01 WS-INPUT-PATH                PIC X(256) VALUE "eod-input.dat".
01 WS-POSTINGS-PATH             PIC X(256) VALUE "eod-postings.dat".
01 WS-REPORT-PATH               PIC X(256) VALUE "eod-report.txt".
01 WS-ENV-VALUE                 PIC X(256).
01 WS-IN-STATUS                 PIC XX VALUE "00".
01 WS-OUT-STATUS                PIC XX VALUE "00".
01 WS-RPT-STATUS                PIC XX VALUE "00".
01 WS-EOF-FLAG                  PIC X VALUE "N".
01 WS-TRAILER-SEEN              PIC X VALUE "N".
01 WS-RETURN-CODE               PIC 9(4) COMP VALUE 0.

01 WS-BUSINESS-DATE             PIC 9(8) VALUE 0.
01 WS-RATE-BPS                  PIC 9(5) VALUE 0.
01 WS-FEE-MINOR                 PIC 9(9) VALUE 0.
01 WS-MONTH-END                 PIC X VALUE "N".
01 WS-INT-EXP-ACCT              PIC 9(10) VALUE 0.
01 WS-FEE-INC-ACCT              PIC 9(10) VALUE 0.

01 WS-ACCT-COUNT                PIC 9(10) VALUE 0.
01 WS-BALANCE-SUM               PIC S9(13) COMP-3 VALUE 0.
01 WS-TRAILER-COUNT             PIC 9(10) VALUE 0.
01 WS-TRAILER-SUM               PIC S9(13) COMP-3 VALUE 0.
01 WS-TRAILER-OK                PIC X VALUE "N".

01 WS-BALANCE                   PIC S9(13) COMP-3 VALUE 0.
01 WS-INTEREST-RAW              PIC 9(12)V9(9) COMP-3 VALUE 0.
01 WS-INTEREST                  PIC 9(12) VALUE 0.
01 WS-AVAILABLE                 PIC S9(13) COMP-3 VALUE 0.

01 WS-INT-COUNT                 PIC 9(10) VALUE 0.
01 WS-INT-TOTAL                 PIC 9(12) VALUE 0.
01 WS-FEE-COUNT                 PIC 9(10) VALUE 0.
01 WS-FEE-TOTAL                 PIC 9(12) VALUE 0.
01 WS-SKIP-COUNT                PIC 9(10) VALUE 0.
01 WS-OUT-COUNT                 PIC 9(10) VALUE 0.

*> Display helpers for the report (edited pictures).
01 WS-AMT-DISP                  PIC ZZZ,ZZZ,ZZZ,ZZ9.
01 WS-COUNT-DISP                PIC 9(10).
01 WS-TOTAL-DISP                PIC ZZZ,ZZZ,ZZZ,ZZ9.

PROCEDURE DIVISION.
MAIN-PARA.
    PERFORM INITIALISE-PARA
    IF WS-RETURN-CODE = 0
        PERFORM READ-HEADER-PARA
    END-IF
    IF WS-RETURN-CODE = 0
        PERFORM WRITE-REPORT-HEADER-PARA
        PERFORM PROCESS-ACCOUNTS-PARA
            UNTIL WS-EOF-FLAG = "Y"
        PERFORM CHECK-TRAILER-PARA
        PERFORM WRITE-OUTPUT-TRAILER-PARA
        PERFORM WRITE-REPORT-SUMMARY-PARA
    END-IF
    IF WS-IN-STATUS = "00"
        CLOSE EOD-INPUT
    END-IF
    IF WS-OUT-STATUS = "00"
        CLOSE EOD-POSTINGS
    END-IF
    IF WS-RPT-STATUS = "00"
        CLOSE EOD-REPORT
    END-IF
    STOP RUN RETURNING WS-RETURN-CODE.

INITIALISE-PARA.
    ACCEPT WS-ENV-VALUE FROM ENVIRONMENT "LILIUM_EOD_INPUT"
    IF WS-ENV-VALUE NOT = SPACES
        MOVE WS-ENV-VALUE TO WS-INPUT-PATH
    END-IF
    ACCEPT WS-ENV-VALUE FROM ENVIRONMENT "LILIUM_EOD_POSTINGS"
    IF WS-ENV-VALUE NOT = SPACES
        MOVE WS-ENV-VALUE TO WS-POSTINGS-PATH
    END-IF
    ACCEPT WS-ENV-VALUE FROM ENVIRONMENT "LILIUM_EOD_REPORT"
    IF WS-ENV-VALUE NOT = SPACES
        MOVE WS-ENV-VALUE TO WS-REPORT-PATH
    END-IF
    OPEN INPUT EOD-INPUT
    OPEN OUTPUT EOD-POSTINGS
    OPEN OUTPUT EOD-REPORT
    IF WS-IN-STATUS NOT = "00"
        OR WS-OUT-STATUS NOT = "00"
        OR WS-RPT-STATUS NOT = "00"
        DISPLAY "LILEOD01: file open failed in=" WS-IN-STATUS
            " out=" WS-OUT-STATUS " rpt=" WS-RPT-STATUS
        MOVE 8 TO WS-RETURN-CODE
    END-IF.

READ-HEADER-PARA.
    READ EOD-INPUT
        AT END MOVE "Y" TO WS-EOF-FLAG
    END-READ
    IF WS-EOF-FLAG = "Y" OR IN-REC(1:1) NOT = "H"
        DISPLAY "LILEOD01: missing H header record"
        MOVE 8 TO WS-RETURN-CODE
    ELSE
        MOVE IN-H-DATE TO WS-BUSINESS-DATE
        MOVE IN-H-RATE-BPS TO WS-RATE-BPS
        MOVE IN-H-FEE-MINOR TO WS-FEE-MINOR
        MOVE IN-H-MONTH-END TO WS-MONTH-END
        MOVE IN-H-INT-EXP-ACCT TO WS-INT-EXP-ACCT
        MOVE IN-H-FEE-INC-ACCT TO WS-FEE-INC-ACCT
    END-IF.

WRITE-REPORT-HEADER-PARA.
    MOVE "LILIUM BANK - END OF DAY BATCH REPORT (LILEOD01)"
        TO RPT-REC
    WRITE RPT-REC
    MOVE "ENGINE: GNUCOBOL (compiled COBOL program LILEOD01)"
        TO RPT-REC
    WRITE RPT-REC
    MOVE SPACES TO RPT-REC
    STRING
        "BUSINESS DATE: " WS-BUSINESS-DATE
        "  MONTH-END: " WS-MONTH-END
        "  SAVINGS RATE BPS: " WS-RATE-BPS
        "  MONTHLY FEE MINOR: " WS-FEE-MINOR
        INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    MOVE "---" TO RPT-REC
    WRITE RPT-REC.

PROCESS-ACCOUNTS-PARA.
    READ EOD-INPUT
        AT END MOVE "Y" TO WS-EOF-FLAG
    END-READ
    IF WS-EOF-FLAG NOT = "Y"
        EVALUATE IN-REC(1:1)
            WHEN "A"
                PERFORM PROCESS-ACCOUNT-PARA
            WHEN "T"
                MOVE IN-T-COUNT TO WS-TRAILER-COUNT
                IF IN-T-SUM-SIGN = "-"
                    COMPUTE WS-TRAILER-SUM = 0 - IN-T-SUM-ABS
                ELSE
                    MOVE IN-T-SUM-ABS TO WS-TRAILER-SUM
                END-IF
                MOVE "Y" TO WS-TRAILER-SEEN
            WHEN OTHER
                DISPLAY "LILEOD01: unknown record type "
                    IN-REC(1:1)
                MOVE 8 TO WS-RETURN-CODE
        END-EVALUATE
    END-IF.

PROCESS-ACCOUNT-PARA.
    ADD 1 TO WS-ACCT-COUNT
    IF IN-A-BAL-SIGN = "-"
        COMPUTE WS-BALANCE = 0 - IN-A-BAL-ABS
    ELSE
        MOVE IN-A-BAL-ABS TO WS-BALANCE
    END-IF
    ADD WS-BALANCE TO WS-BALANCE-SUM
    EVALUATE TRUE
        WHEN IN-A-TYPE = "S"
            PERFORM INTEREST-PARA
        WHEN IN-A-TYPE = "C" AND WS-MONTH-END = "Y"
            PERFORM FEE-PARA
    END-EVALUATE.

INTEREST-PARA.
*> One day ACT/365, half-up to whole minor units: compute the
*> exact value, add 0.5, let the integer field truncate.
    IF WS-BALANCE > 0
        COMPUTE WS-INTEREST-RAW =
            WS-BALANCE * WS-RATE-BPS / 3650000
        COMPUTE WS-INTEREST = WS-INTEREST-RAW + 0.5
        IF WS-INTEREST > 0
            MOVE SPACES TO OUT-REC
            MOVE "P" TO OUT-P-TYPE
            MOVE WS-BUSINESS-DATE TO OUT-P-DATE
            MOVE IN-A-ACCT-ID TO OUT-P-ACCT-ID
            MOVE WS-INT-EXP-ACCT TO OUT-P-CONTRA-ID
            MOVE "I" TO OUT-P-KIND
            MOVE WS-INTEREST TO OUT-P-AMOUNT
            MOVE IN-A-ACCT-NUMBER TO OUT-P-ACCT-NUMBER
            WRITE OUT-REC
            ADD 1 TO WS-INT-COUNT WS-OUT-COUNT
            ADD WS-INTEREST TO WS-INT-TOTAL
            MOVE WS-INTEREST TO WS-AMT-DISP
            MOVE SPACES TO RPT-REC
            STRING
                "INTEREST ACCT " IN-A-ACCT-ID
                " AMOUNT-MINOR " WS-AMT-DISP
                INTO RPT-REC
            END-STRING
            WRITE RPT-REC
        END-IF
    END-IF.

FEE-PARA.
    COMPUTE WS-AVAILABLE = WS-BALANCE + IN-A-OVERDRAFT
    EVALUATE TRUE
        WHEN IN-A-STATUS = "F"
            PERFORM FEE-SKIP-FROZEN-PARA
        WHEN WS-AVAILABLE < WS-FEE-MINOR
            PERFORM FEE-SKIP-AM04-PARA
        WHEN OTHER
            MOVE SPACES TO OUT-REC
            MOVE "P" TO OUT-P-TYPE
            MOVE WS-BUSINESS-DATE TO OUT-P-DATE
            MOVE IN-A-ACCT-ID TO OUT-P-ACCT-ID
            MOVE WS-FEE-INC-ACCT TO OUT-P-CONTRA-ID
            MOVE "F" TO OUT-P-KIND
            MOVE WS-FEE-MINOR TO OUT-P-AMOUNT
            MOVE IN-A-ACCT-NUMBER TO OUT-P-ACCT-NUMBER
            WRITE OUT-REC
            ADD 1 TO WS-FEE-COUNT WS-OUT-COUNT
            ADD WS-FEE-MINOR TO WS-FEE-TOTAL
            MOVE WS-FEE-MINOR TO WS-AMT-DISP
            MOVE SPACES TO RPT-REC
            STRING
                "FEE      ACCT " IN-A-ACCT-ID
                " AMOUNT-MINOR " WS-AMT-DISP
                INTO RPT-REC
            END-STRING
            WRITE RPT-REC
    END-EVALUATE.

FEE-SKIP-FROZEN-PARA.
    MOVE "FROZEN" TO WS-ENV-VALUE
    PERFORM WRITE-EXCEPTION-PARA.

FEE-SKIP-AM04-PARA.
    MOVE "AM04" TO WS-ENV-VALUE
    PERFORM WRITE-EXCEPTION-PARA.

WRITE-EXCEPTION-PARA.
*> WS-ENV-VALUE carries the reason code into this paragraph.
    MOVE SPACES TO OUT-REC
    MOVE "X" TO OUT-X-TYPE
    MOVE WS-BUSINESS-DATE TO OUT-X-DATE
    MOVE IN-A-ACCT-ID TO OUT-X-ACCT-ID
    MOVE "F" TO OUT-X-KIND
    MOVE WS-ENV-VALUE(1:8) TO OUT-X-REASON
    MOVE WS-FEE-MINOR TO OUT-X-AMOUNT
    MOVE IN-A-ACCT-NUMBER TO OUT-X-ACCT-NUMBER
    WRITE OUT-REC
    ADD 1 TO WS-SKIP-COUNT WS-OUT-COUNT
    MOVE WS-FEE-MINOR TO WS-AMT-DISP
    MOVE SPACES TO RPT-REC
    STRING
        "FEE-SKIP ACCT " IN-A-ACCT-ID
        " REASON " WS-ENV-VALUE(1:8)
        " AMOUNT-MINOR " WS-AMT-DISP
        INTO RPT-REC
    END-STRING
    WRITE RPT-REC.

CHECK-TRAILER-PARA.
    IF WS-TRAILER-SEEN = "Y"
        AND WS-TRAILER-COUNT = WS-ACCT-COUNT
        AND WS-TRAILER-SUM = WS-BALANCE-SUM
        MOVE "Y" TO WS-TRAILER-OK
    ELSE
        MOVE "N" TO WS-TRAILER-OK
        MOVE 8 TO WS-RETURN-CODE
    END-IF.

WRITE-OUTPUT-TRAILER-PARA.
    MOVE SPACES TO OUT-REC
    MOVE "T" TO OUT-T-TYPE
    MOVE WS-OUT-COUNT TO OUT-T-COUNT
    MOVE WS-INT-TOTAL TO OUT-T-INT-TOTAL
    MOVE WS-FEE-TOTAL TO OUT-T-FEE-TOTAL
    MOVE WS-SKIP-COUNT TO OUT-T-SKIPPED
    WRITE OUT-REC.

WRITE-REPORT-SUMMARY-PARA.
    MOVE "---" TO RPT-REC
    WRITE RPT-REC
    MOVE WS-ACCT-COUNT TO WS-COUNT-DISP
    MOVE SPACES TO RPT-REC
    STRING "ACCOUNTS PROCESSED: " WS-COUNT-DISP INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    MOVE WS-INT-COUNT TO WS-COUNT-DISP
    MOVE WS-INT-TOTAL TO WS-TOTAL-DISP
    MOVE SPACES TO RPT-REC
    STRING
        "INTEREST POSTINGS: " WS-COUNT-DISP
        " TOTAL-MINOR " WS-TOTAL-DISP
        INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    MOVE WS-FEE-COUNT TO WS-COUNT-DISP
    MOVE WS-FEE-TOTAL TO WS-TOTAL-DISP
    MOVE SPACES TO RPT-REC
    STRING
        "FEE POSTINGS: " WS-COUNT-DISP
        " TOTAL-MINOR " WS-TOTAL-DISP
        INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    MOVE WS-SKIP-COUNT TO WS-COUNT-DISP
    MOVE SPACES TO RPT-REC
    STRING "FEE SKIPPED: " WS-COUNT-DISP INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    MOVE "TRIAL BALANCE CHECK: EVERY POSTING IS A BALANCED PAIR"
        TO RPT-REC
    WRITE RPT-REC
    MOVE SPACES TO RPT-REC
    STRING
        "  INTEREST CREDITS = EXPENSE DEBITS = " WS-INT-TOTAL
        " MINOR; FEE DEBITS = INCOME CREDITS = " WS-FEE-TOTAL
        " MINOR; NET 0"
        INTO RPT-REC
    END-STRING
    WRITE RPT-REC
    IF WS-TRAILER-OK = "Y"
        MOVE "INPUT TRAILER CHECK: OK" TO RPT-REC
    ELSE
        MOVE "INPUT TRAILER CHECK: MISMATCH - DO NOT IMPORT"
            TO RPT-REC
    END-IF
    WRITE RPT-REC
    MOVE "END OF REPORT" TO RPT-REC
    WRITE RPT-REC.
