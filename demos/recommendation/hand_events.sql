CREATE TABLE events (
    user_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    rating INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY (user_id, item_id)
);
INSERT INTO events VALUES
    (1,10,5,1), (2,10,4,1), (2,20,5,1), (3,30,4,1), (1,99,1,1),
    (1,20,4,2), (3,40,5,2), (4,99,5,2), (2,30,2,2), (5,50,5,2),
    (1,30,5,3), (2,99,4,3), (3,50,4,3), (4,60,4,3), (5,10,1,3),
    (1,40,5,4), (2,50,4,4), (3,60,5,4), (4,70,5,4), (5,20,4,4),
    (1,70,5,5), (2,80,4,5), (3,10,5,5), (4,20,4,5), (5,99,5,5);
