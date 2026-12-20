-- Run as the setup owner in the YOUR-DB database. Only this demo schema is used.
SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF SCHEMA_ID(N'finpilot_creatio_mock') IS NULL
    EXEC(N'CREATE SCHEMA finpilot_creatio_mock AUTHORIZATION dbo');

IF OBJECT_ID(N'finpilot_creatio_mock.Deals', N'U') IS NULL
    CREATE TABLE finpilot_creatio_mock.Deals (
        DealId varchar(50) NOT NULL PRIMARY KEY,
        DocumentNumber varchar(80) NOT NULL UNIQUE,
        AccountId varchar(40) NOT NULL,
        AccountName nvarchar(200) NOT NULL,
        Amount decimal(18,2) NOT NULL CHECK (Amount > 0),
        Currency char(3) NOT NULL CHECK (Currency = 'INR'),
        DueDate date NOT NULL,
        CreatedDate date NOT NULL,
        Status varchar(20) NOT NULL
    );

IF OBJECT_ID(N'finpilot_creatio_mock.BankCredits', N'U') IS NULL
    CREATE TABLE finpilot_creatio_mock.BankCredits (
        CreditId varchar(50) NOT NULL PRIMARY KEY,
        BankReference varchar(120) NOT NULL UNIQUE,
        Amount decimal(18,2) NOT NULL CHECK (Amount > 0),
        CreditDate date NOT NULL,
        AccountId varchar(40) NULL,
        Posted bit NOT NULL
    );

IF OBJECT_ID(N'finpilot_creatio_mock.PlannedPayments', N'U') IS NULL
    CREATE TABLE finpilot_creatio_mock.PlannedPayments (
        PaymentId varchar(50) NOT NULL PRIMARY KEY,
        DealId varchar(50) NOT NULL REFERENCES finpilot_creatio_mock.Deals (DealId),
        Amount decimal(18,2) NOT NULL CHECK (Amount > 0),
        PlannedDate date NOT NULL,
        Status varchar(20) NOT NULL
    );

IF NOT EXISTS (SELECT 1 FROM finpilot_creatio_mock.Deals WHERE DealId = 'MCK-001')
    INSERT INTO finpilot_creatio_mock.Deals
        (DealId, DocumentNumber, AccountId, AccountName, Amount, Currency, DueDate, CreatedDate, Status)
    VALUES
        ('MCK-001', 'INV-MCK-001', 'CRM-MCK-001', N'Harbor Office Supplies',
         12500.00, 'INR', DATEADD(day, -12, CONVERT(date, SYSUTCDATETIME())),
         DATEADD(day, -42, CONVERT(date, SYSUTCDATETIME())), 'Open');

COMMIT TRANSACTION;
