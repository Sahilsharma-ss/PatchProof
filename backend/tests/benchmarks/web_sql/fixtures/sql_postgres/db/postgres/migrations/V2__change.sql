ALTER TABLE users RENAME COLUMN email TO mail;
ALTER TABLE users DROP COLUMN age;
ALTER TABLE orgs RENAME TO companies;
CREATE TABLE audit (id int, who int, what text);
