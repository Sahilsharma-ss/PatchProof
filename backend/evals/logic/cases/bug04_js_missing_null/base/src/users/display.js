export function displayName(user) {
  return user.profile?.nickname ?? user.email;
}
