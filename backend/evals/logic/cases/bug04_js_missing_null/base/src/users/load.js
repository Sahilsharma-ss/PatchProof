export function fromRow(row) {
  return { email: row.email, profile: row.profile_json ? JSON.parse(row.profile_json) : null };
}
