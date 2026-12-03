package com.patchproof.springtest;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.stereotype.Repository;
import org.springframework.web.bind.annotation.*;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.scheduling.annotation.EnableAsync;

import jakarta.persistence.*;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;

import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;

import java.time.Clock;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;
import java.util.stream.Collectors;

/*
 * Main Spring Boot application
 */
@SpringBootApplication
@EnableAsync
public class SpringBootParserSample {

    public static void main(String[] args) {
        SpringApplication.run(SpringBootParserSample.class, args);
    }

    @Bean
    public Clock applicationClock() {
        return Clock.systemDefaultZone();
    }
}

/*
 * JPA Entity
 */
@Entity
@Table(name = "users")
class UserEntity {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @NotBlank
    @Column(nullable = false)
    private String name;

    @Column(unique = true, nullable = false)
    private String email;

    @Column(name = "created_at")
    private LocalDateTime createdAt;

    @ManyToOne(fetch = FetchType.LAZY)
    @JoinColumn(name = "department_id")
    private DepartmentEntity department;

    @OneToMany(mappedBy = "department", cascade = CascadeType.ALL)
    private List<UserEntity> relatedUsers;

    protected UserEntity() {}

    public UserEntity(String name, String email) {
        this.name = name;
        this.email = email;
        this.createdAt = LocalDateTime.now();
    }

    public Long getId() {
        return id;
    }

    public String getName() {
        return name;
    }

    public String getEmail() {
        return email;
    }

    public void updateName(String name) {
        this.name = name;
    }
}

/*
 * Related entity
 */
@Entity
@Table(name = "departments")
class DepartmentEntity {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private String departmentName;

    public DepartmentEntity() {}

    public DepartmentEntity(String departmentName) {
        this.departmentName = departmentName;
    }
}

/*
 * DTOs and validation
 */
record CreateUserRequest(
    @NotBlank String name,
    @NotBlank String email
) {}

record UserResponse(Long id, String name, String email) {

    static UserResponse from(UserEntity entity) {
        return new UserResponse(
            entity.getId(),
            entity.getName(),
            entity.getEmail()
        );
    }
}

/*
 * Spring Data repository
 */
@Repository
interface UserRepository extends JpaRepository<UserEntity, Long> {

    Optional<UserEntity> findByEmail(String email);

    boolean existsByEmail(String email);

    Page<UserEntity> findByNameContainingIgnoreCase(
        String name,
        Pageable pageable
    );
}

/*
 * Service layer
 */
@Service
class UserService {

    private final UserRepository userRepository;
    private final Clock clock;

    @Value("${app.user.max-results:100}")
    private int maxResults;

    public UserService(
        UserRepository userRepository,
        Clock clock
    ) {
        this.userRepository = userRepository;
        this.clock = clock;
    }

    @Transactional
    public UserResponse createUser(CreateUserRequest request) {

        if (userRepository.existsByEmail(request.email())) {
            throw new UserAlreadyExistsException(request.email());
        }

        UserEntity entity = new UserEntity(
            request.name(),
            request.email()
        );

        UserEntity saved = userRepository.save(entity);

        return UserResponse.from(saved);
    }

    @Transactional(readOnly = true)
    public UserResponse getUser(Long id) {

        UserEntity entity = userRepository.findById(id)
            .orElseThrow(() -> new UserNotFoundException(id));

        return UserResponse.from(entity);
    }

    @Transactional(readOnly = true)
    public List<UserResponse> getAllUsers() {

        return userRepository.findAll()
            .stream()
            .limit(maxResults)
            .map(UserResponse::from)
            .collect(Collectors.toList());
    }

    @Transactional
    public UserResponse updateUser(
        Long id,
        CreateUserRequest request
    ) {
        UserEntity entity = userRepository.findById(id)
            .orElseThrow(() -> new UserNotFoundException(id));

        entity.updateName(request.name());

        return UserResponse.from(entity);
    }

    @Transactional
    public void deleteUser(Long id) {
        if (!userRepository.existsById(id)) {
            throw new UserNotFoundException(id);
        }

        userRepository.deleteById(id);
    }

    public LocalDateTime currentTime() {
        return LocalDateTime.now(clock);
    }
}

/*
 * REST controller
 */
@RestController
@RequestMapping("/api/v1/users")
class UserController {

    private final UserService userService;

    public UserController(UserService userService) {
        this.userService = userService;
    }

    @GetMapping("/{id}")
    public ResponseEntity<UserResponse> getUser(
        @PathVariable("id") Long id
    ) {
        return ResponseEntity.ok(userService.getUser(id));
    }

    @GetMapping
    public ResponseEntity<List<UserResponse>> getAllUsers(
        @RequestParam(defaultValue = "false") boolean active
    ) {
        return ResponseEntity.ok(userService.getAllUsers());
    }

    @PostMapping
    public ResponseEntity<UserResponse> createUser(
        @Valid @RequestBody CreateUserRequest request
    ) {
        return ResponseEntity.ok(userService.createUser(request));
    }

    @PutMapping("/{id}")
    public ResponseEntity<UserResponse> updateUser(
        @PathVariable Long id,
        @Valid @RequestBody CreateUserRequest request
    ) {
        return ResponseEntity.ok(
            userService.updateUser(id, request)
        );
    }

    @DeleteMapping("/{id}")
    public ResponseEntity<Void> deleteUser(
        @PathVariable Long id
    ) {
        userService.deleteUser(id);
        return ResponseEntity.noContent().build();
    }
}

/*
 * Custom exceptions
 */
class UserNotFoundException extends RuntimeException {

    public UserNotFoundException(Long id) {
        super("User not found: " + id);
    }
}

class UserAlreadyExistsException extends RuntimeException {

    public UserAlreadyExistsException(String email) {
        super("User already exists: " + email);
    }
}

/*
 * Global exception handling
 */
@RestControllerAdvice
class GlobalExceptionHandler {

    @ExceptionHandler(UserNotFoundException.class)
    public ResponseEntity<String> handleNotFound(
        UserNotFoundException exception
    ) {
        return ResponseEntity.status(404).body(exception.getMessage());
    }

    @ExceptionHandler(UserAlreadyExistsException.class)
    public ResponseEntity<String> handleDuplicate(
        UserAlreadyExistsException exception
    ) {
        return ResponseEntity.status(409).body(exception.getMessage());
    }
}

/*
 * Additional Spring configuration
 */
@Configuration
class ApplicationConfiguration {

    @Bean
    public String applicationIdentifier() {
        return "PatchProof-Spring-Test";
    }
}
