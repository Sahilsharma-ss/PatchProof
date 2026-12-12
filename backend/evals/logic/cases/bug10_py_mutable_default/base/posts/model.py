class Post:
    def __init__(self, title, tags=None):
        self.title = title
        self.tags = list(tags) if tags else []
