-- The scripted backend's load-test settings, so every load result can record them (docs/adr/0038).
ALTER TABLE investigator.service_info ADD COLUMN IF NOT EXISTS scripted_delay_s double precision
    NOT NULL DEFAULT 0;
ALTER TABLE investigator.service_info ADD COLUMN IF NOT EXISTS scripted_cost text
    NOT NULL DEFAULT 'zero';
ALTER TABLE investigator.service_info ADD COLUMN IF NOT EXISTS scripted_cache boolean
    NOT NULL DEFAULT false;
