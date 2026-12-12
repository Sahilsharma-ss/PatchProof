import { findUser } from "../db/users.js";

export async function getProfile(req, res, db) {
  const user = await findUser(db, req.params.id);
  if (!user) return res.status(404).send("not found");
  return res.json({ id: user.id, email: user.email });
}
