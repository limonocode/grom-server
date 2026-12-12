-- Store._migrate_records authenticates and re-encrypts the rows in this transaction.
BEGIN IMMEDIATE;
ALTER TABLE records RENAME TO old_records;
CREATE TABLE records (
 uid INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
 kind TEXT NOT NULL,
 lookup BLOB NOT NULL,
 value BLOB NOT NULL,
 PRIMARY KEY(uid,kind,lookup)
);
