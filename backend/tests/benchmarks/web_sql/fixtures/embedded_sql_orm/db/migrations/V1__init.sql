CREATE TABLE users (id int PRIMARY KEY, email text, org_id int);
CREATE TABLE orders (id int, total int, user_id int);
CREATE TABLE user_profile (id int, bio text);
