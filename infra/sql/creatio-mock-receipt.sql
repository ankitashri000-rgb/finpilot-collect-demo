-- Run as the setup owner after the first morning run.
-- FinPilot's read-only login does not execute this script.
IF NOT EXISTS (
    SELECT 1 FROM finpilot_creatio_mock.BankCredits WHERE CreditId = 'CREDIT-MCK-001'
)
    INSERT INTO finpilot_creatio_mock.BankCredits
        (CreditId, BankReference, Amount, CreditDate, AccountId, Posted)
    VALUES
        ('CREDIT-MCK-001', 'CRM-NEFT-MCK-001', 12500.00, CONVERT(date, SYSUTCDATETIME()),
         'CRM-MCK-001', 0);
