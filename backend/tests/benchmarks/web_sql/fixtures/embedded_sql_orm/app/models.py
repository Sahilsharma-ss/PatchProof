class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer)
    total = Column("total", Integer)
    ghost = Column(String)
