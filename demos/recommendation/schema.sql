PRAGMA foreign_keys = ON;
CREATE TABLE replay_windows (
    window_id INTEGER PRIMARY KEY,
    validation_start INTEGER NOT NULL,
    test_start INTEGER NOT NULL,
    test_end INTEGER,
    train_events INTEGER NOT NULL,
    validation_events INTEGER NOT NULL,
    test_events INTEGER NOT NULL,
    selected_method TEXT,
    status TEXT NOT NULL,
    reason TEXT
);
CREATE TABLE replay_scores (
    window_id INTEGER NOT NULL REFERENCES replay_windows,
    period TEXT NOT NULL,
    method TEXT NOT NULL,
    eligible_users INTEGER NOT NULL,
    hit_users INTEGER,
    reason TEXT,
    PRIMARY KEY (window_id, period, method),
    CHECK ((eligible_users = 0 AND hit_users IS NULL AND reason IS NOT NULL)
        OR (eligible_users > 0 AND hit_users IS NOT NULL
            AND hit_users BETWEEN 0 AND eligible_users AND reason IS NULL))
);
CREATE TABLE model (
    source TEXT NOT NULL,
    selected_method TEXT NOT NULL,
    events INTEGER NOT NULL,
    schema_version INTEGER NOT NULL,
    dataset_type TEXT NOT NULL,
    user_count INTEGER NOT NULL,
    item_count INTEGER NOT NULL,
    selection_window INTEGER REFERENCES replay_windows,
    training_through INTEGER NOT NULL,
    clock_type TEXT NOT NULL
);
CREATE TABLE scores (
    period TEXT NOT NULL,
    method TEXT NOT NULL,
    eligible_users INTEGER NOT NULL,
    hits INTEGER,
    PRIMARY KEY (period, method)
);
CREATE TABLE user_profiles (
    user_id INTEGER PRIMARY KEY,
    past_ratings INTEGER NOT NULL,
    positives INTEGER NOT NULL
);
CREATE TABLE item_labels (
    item_id INTEGER PRIMARY KEY,
    title TEXT
);
CREATE TABLE recommendations (
    user_id INTEGER NOT NULL REFERENCES user_profiles,
    rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 10),
    item_id INTEGER NOT NULL REFERENCES item_labels,
    reason_code TEXT NOT NULL,
    strongest_contributing_item_id INTEGER REFERENCES item_labels,
    supporting_count INTEGER NOT NULL CHECK (supporting_count > 0),
    PRIMARY KEY (user_id, rank),
    UNIQUE (user_id, item_id),
    CHECK ((reason_code = 'strongest_contributor' AND strongest_contributing_item_id IS NOT NULL)
        OR (reason_code IN ('popularity', 'zero_similarity') AND strongest_contributing_item_id IS NULL))
);
CREATE TABLE popular_items (
    rank INTEGER PRIMARY KEY CHECK (rank BETWEEN 1 AND 10),
    item_id INTEGER NOT NULL UNIQUE REFERENCES item_labels,
    reason_code TEXT NOT NULL CHECK (reason_code = 'popularity'),
    supporting_count INTEGER NOT NULL CHECK (supporting_count > 0)
);
