def sync_all(repo, items):
    saved = [item.key for item in items if repo.save(item)]
    return {"saved": saved, "failed": [i.key for i in items if i.key not in saved]}
