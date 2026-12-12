export async function findUser(db, id) {
  const rows = await db.query("select * from users where id = $1", [id]);
  return rows[0] ?? null;
}
