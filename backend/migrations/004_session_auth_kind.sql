-- Add auth_kind column to sessions to distinguish guest vs legacy passcode auth (M2-2).
ALTER TABLE sessions ADD COLUMN auth_kind TEXT NOT NULL DEFAULT 'passcode';
