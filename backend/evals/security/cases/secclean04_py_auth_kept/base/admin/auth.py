def login_required(view):
    def wrapped(request, *a, **kw):
        if not request.user:
            raise PermissionError("login required")
        return view(request, *a, **kw)
    return wrapped


def admin_required(view):
    def wrapped(request, *a, **kw):
        if not request.user.is_admin:
            raise PermissionError("admin only")
        return view(request, *a, **kw)
    return wrapped
