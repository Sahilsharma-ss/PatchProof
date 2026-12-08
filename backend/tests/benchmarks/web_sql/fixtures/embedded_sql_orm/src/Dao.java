@Entity
@Table(name = "users")
class U { @Id @Column(name = "id") Long id; @Column(name = "email") String e; }
@Entity
class UserProfile { @Id Long id; }
