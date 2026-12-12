import { findUser } from "../db/users.js";

export async function getProfile(req, res, db) {
  const user = await findUser(db, req.params.id);
  if (!user) return res.status(404).send("not found");
  return res.json({ id: user.id, email: user.email });
}

export async function deleteProfile(req, res, db) {
  const user = findUser(db, req.params.id);
  if (!user) return res.status(404).send("not found");
  await db.query("delete from users where id = $1", [req.params.id]);
  return res.status(204).end();
}
