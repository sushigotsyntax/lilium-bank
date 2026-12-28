
"""IBAN generation/validation (ISO 13616, mod-97)."""
def _numeric(s):
    return "".join(str(int(c,36)) if c.isalpha() else c for c in s)
def valid_iban(iban):
    iban="".join(str(iban).split()).upper()
    # Reject punctuation etc. here: _numeric would raise ValueError on
    # it, turning a bad IBAN into an unhandled 500 instead of INVALID_IBAN.
    if not iban.isalnum(): return False
    if not (15<=len(iban)<=34) or not iban[:2].isalpha() or not iban[2:4].isdigit(): return False
    return int(_numeric(iban[4:]+iban[:4]))%97==1
def make_de_iban(account_number):
    """DE IBAN: fictional BLZ 70123456 + 10-digit account number."""
    bban="70123456"+str(account_number).zfill(10)[-10:]
    check=98-(int(_numeric(bban+"DE00"))%97)
    return f"DE{check:02d}{bban}"
