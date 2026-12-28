-- migrations/016_deleted_executions.sql
-- Executions the user deleted from the positions history. The importer skips
-- these keys so a deleted trade is not re-ingested from the NinjaTrader files.
-- Same key columns as executions' primary key. No FK on purpose: the row must
-- outlive the execution it describes.
CREATE TABLE deleted_executions (
  nt_execution_id TEXT NOT NULL,
  account         TEXT NOT NULL,
  deleted_at      INTEGER NOT NULL,
  PRIMARY KEY (nt_execution_id, account)
);
