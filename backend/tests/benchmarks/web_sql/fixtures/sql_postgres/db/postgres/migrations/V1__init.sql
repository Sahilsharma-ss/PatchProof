CREATE TABLE orgs (id serial PRIMARY KEY, name text NOT NULL);
CREATE TABLE users (id serial PRIMARY KEY, org_id int REFERENCES orgs(id), email text, age int);
CREATE INDEX users_org_idx ON users (org_id);
CREATE VIEW v_users AS SELECT u.id, u.email, o.name FROM users u JOIN orgs o ON o.id = u.org_id;
