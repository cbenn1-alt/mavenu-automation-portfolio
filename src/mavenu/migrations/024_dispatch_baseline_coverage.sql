ALTER TABLE dispatch_runs ADD COLUMN baseline_assigned_count INTEGER
    CHECK (baseline_assigned_count >= 0);
ALTER TABLE dispatch_runs ADD COLUMN same_job_set INTEGER
    CHECK (same_job_set IN (0, 1));
