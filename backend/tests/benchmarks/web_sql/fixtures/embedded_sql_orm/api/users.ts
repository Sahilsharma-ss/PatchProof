export const q = (db) => db.query("SELECT mail FROM users WHERE id = $1", [1]);
