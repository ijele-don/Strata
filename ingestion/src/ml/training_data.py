"""
Synthetic bootstrap training examples for the reserve line classifier.

These examples are SYNTHETIC — generated from the vocabulary of published
attestation reports but not extracted from any proprietary document.
Confidence on real PDFs will be low with only these examples; operators
must supply their own labelled dataset via the review queue feedback loop.

Format: (line_text, canonical_category_code)
"""

SYNTHETIC_TRAINING_EXAMPLES: list[tuple[str, str]] = [
    # InsuredBankCash
    ("Cash and cash equivalents held at FDIC-insured banks",   "InsuredBankCash"),
    ("Insured bank deposits",                                   "InsuredBankCash"),
    ("Cash in FDIC insured demand deposit accounts",           "InsuredBankCash"),
    ("Bank deposits",                                           "InsuredBankCash"),
    ("Cash held at insured depository institutions",           "InsuredBankCash"),
    ("Demand deposits at US commercial banks",                 "InsuredBankCash"),

    # ReposOvernight
    ("Overnight repurchase agreements collateralised by USTs", "ReposOvernight"),
    ("Repo agreements — overnight",                            "ReposOvernight"),
    ("Treasury-backed reverse repos overnight",                "ReposOvernight"),
    ("Reverse repurchase agreements maturing next business day", "ReposOvernight"),

    # TBillShort
    ("US Treasury bills maturing within 90 days",             "TBillShort"),
    ("Treasury bills",                                         "TBillShort"),
    ("T-bills, 1–3 month",                                     "TBillShort"),
    ("US T-bills less than 93 days",                           "TBillShort"),
    ("Short-dated Treasury bills",                             "TBillShort"),
    ("US Government securities — Treasury bills",              "TBillShort"),

    # NoteShort
    ("Treasury notes with residual maturity under 12 months", "NoteShort"),
    ("US Treasury notes — short maturity",                     "NoteShort"),
    ("Government notes 6–12 months",                           "NoteShort"),

    # MMFGovt
    ("Government money market fund shares",                    "MMFGovt"),
    ("US government money market mutual funds",                "MMFGovt"),
    ("SEC-registered government MMF",                          "MMFGovt"),
    ("Money market funds — government",                        "MMFGovt"),
    ("BlackRock government liquidity fund",                    "MMFGovt"),
    ("Fidelity government money market",                       "MMFGovt"),

    # MMFPrime
    ("Prime money market fund shares",                         "MMFPrime"),
    ("SEC 2a-7 prime money market fund",                       "MMFPrime"),
    ("Prime MMF",                                              "MMFPrime"),

    # TokenizedFundShare
    ("Franklin Templeton FOBXX tokenized shares",              "TokenizedFundShare"),
    ("Tokenized money market fund",                            "TokenizedFundShare"),
    ("On-chain fund share — tokenized treasury product",       "TokenizedFundShare"),
    ("Tokenised US government fund",                           "TokenizedFundShare"),

    # TimeDeposits
    ("Fixed-term bank deposits",                               "TimeDeposits"),
    ("Certificate of deposit — 90 day",                        "TimeDeposits"),
    ("CDs at US banks",                                        "TimeDeposits"),
    ("Time deposits",                                          "TimeDeposits"),

    # CommercialPaper
    ("A1/P1 commercial paper",                                 "CommercialPaper"),
    ("High-grade commercial paper",                            "CommercialPaper"),
    ("Corporate commercial paper rated A1",                    "CommercialPaper"),

    # Corporate
    ("Investment-grade corporate bonds",                       "Corporate"),
    ("Corporate notes — IG rated",                             "Corporate"),

    # Other
    ("Other reserve assets",                                   "Other"),
    ("Miscellaneous",                                          "Other"),
    ("Unclassified reserve assets",                            "Other"),

    # SovereignBillShort (Taxonomy v2)
    ("Eurozone sovereign treasury bills under 90 days",        "SovereignBillShort"),
    ("Brazilian LFT short-term sovereign bills",               "SovereignBillShort"),
    ("Nigerian 91-day sovereign treasury bills",               "SovereignBillShort"),
    ("Short-dated non-US government treasury bills",           "SovereignBillShort"),

    # CentralBankDeposit (Taxonomy v2)
    ("ECB deposit facility reserve balance",                   "CentralBankDeposit"),
    ("Central bank settlement reserve account",                "CentralBankDeposit"),
    ("Direct central bank liquidity deposit",                  "CentralBankDeposit"),

    # UninsuredBankCash (Taxonomy v2)
    ("Uninsured commercial bank demand deposits",              "UninsuredBankCash"),
    ("Cash held above deposit insurance limits at bank",       "UninsuredBankCash"),
    ("Uninsured cash balances at partner banks",               "UninsuredBankCash"),

    # PerpHedgedCollateral (Taxonomy v3)
    ("Delta-neutral perpetual futures hedged spot ETH",        "PerpHedgedCollateral"),
    ("Perp-hedged synthetic dollar backing collateral",        "PerpHedgedCollateral"),

    # ExchangeCustody (Taxonomy v3)
    ("Off-exchange settlement margin custody",                 "ExchangeCustody"),
    ("Centralized exchange derivatives margin collateral",     "ExchangeCustody"),

    # EquityETF (Taxonomy v3)
    ("Tokenized Nasdaq-100 equity ETF shares",                 "EquityETF"),
    ("On-chain index ETF collateral shares",                   "EquityETF"),
]
