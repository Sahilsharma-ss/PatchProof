package com.patchproof.parser;

import java.io.IOException;
import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.CompletableFuture;
import java.util.function.Function;
import java.util.stream.Collectors;

import static java.lang.Math.max;
import static java.lang.Math.min;

// Custom annotation
@interface Audited {
    String value() default "default";
    boolean enabled() default true;
}

// Enum with fields and methods
enum UserRole {
    ADMIN(3),
    DEVELOPER(2),
    VIEWER(1);

    private final int level;

    UserRole(int level) {
        this.level = level;
    }

    public int getLevel() {
        return level;
    }
}

// Record
record UserDTO(
    Long id,
    String name,
    String email,
    UserRole role
) {}

// Generic interface
interface Repository<T, ID> {
    Optional<T> findById(ID id);

    List<T> findAll();

    T save(T entity);

    void delete(ID id);

    default boolean exists(ID id) {
        return findById(id).isPresent();
    }
}

// Generic abstract class
abstract class BaseService<T, ID> {

    protected final Repository<T, ID> repository;

    protected static int serviceCount = 0;

    protected BaseService(Repository<T, ID> repository) {
        this.repository = repository;
        serviceCount++;
    }

    public abstract T getById(ID id);

    public List<T> getAll() {
        return repository.findAll();
    }

    public static int getServiceCount() {
        return serviceCount;
    }
}

// Custom exception
class UserNotFoundException extends RuntimeException {

    public UserNotFoundException(String message) {
        super(message);
    }

    public UserNotFoundException(String message, Throwable cause) {
        super(message, cause);
    }
}

// Main application
public class SampleApplication extends BaseService<UserDTO, Long> {

    private static final int MAX_RETRIES = 3;
    private static final String APPLICATION_NAME = "PatchProof";

    private final Map<Long, UserDTO> cache = new HashMap<>();

    private int requestCount = 0;

    static {
        System.out.println("Initializing " + APPLICATION_NAME);
    }

    // Constructor
    public SampleApplication(Repository<UserDTO, Long> repository) {
        super(repository);
    }

    // Constructor overloading
    public SampleApplication(
        Repository<UserDTO, Long> repository,
        Map<Long, UserDTO> initialCache
    ) {
        super(repository);
        this.cache.putAll(initialCache);
    }

    // Method overriding
    @Override
    @Audited("user-lookup")
    public UserDTO getById(Long id) {

        requestCount++;

        if (cache.containsKey(id)) {
            return cache.get(id);
        }

        return repository.findById(id)
            .orElseThrow(() ->
                new UserNotFoundException("User not found: " + id)
            );
    }

    // Method overloading
    public UserDTO getById(String email) {

        return repository.findAll()
            .stream()
            .filter(user -> user.email().equalsIgnoreCase(email))
            .findFirst()
            .orElseThrow(() ->
                new UserNotFoundException("Email not found: " + email)
            );
    }

    // Generic method
    public <R> List<R> transformUsers(
        List<UserDTO> users,
        Function<UserDTO, R> transformer
    ) {
        return users.stream()
            .map(transformer)
            .collect(Collectors.toList());
    }

    // Varargs
    public int calculateMaximum(int... numbers) {

        int result = Integer.MIN_VALUE;

        for (int number : numbers) {
            result = max(result, number);
        }

        return result;
    }

    // Exception handling and multiple calls
    public void deleteUser(Long id) throws IOException {

        try {
            repository.delete(id);
            cache.remove(id);

        } catch (RuntimeException exception) {

            System.err.println(exception.getMessage());

            throw new IOException(
                "Unable to delete user",
                exception
            );

        } finally {
            System.out.println("Delete operation completed");
        }
    }

    // Async methods and chained callbacks
    public CompletableFuture<UserDTO> fetchUserAsync(Long id) {

        return CompletableFuture.supplyAsync(() -> getById(id))
            .thenApply(user -> {
                System.out.println(user.name());
                return user;
            })
            .exceptionally(exception -> {
                System.err.println(exception.getMessage());
                return null;
            });
    }

    // Nested class
    public static class UserValidator {

        private final int minimumNameLength;

        public UserValidator(int minimumNameLength) {
            this.minimumNameLength = minimumNameLength;
        }

        public boolean isValid(UserDTO user) {

            return user != null
                && user.name() != null
                && user.name().length() >= minimumNameLength;
        }
    }

    // Inner class accessing outer class fields
    private class RequestTracker {

        public void track() {
            requestCount++;
            System.out.println(APPLICATION_NAME);
        }
    }

    // Local class and closure-like behavior
    public Function<Long, UserDTO> createUserFetcher(int retryLimit) {

        int retryCount = 0;

        class Fetcher {

            public UserDTO fetch(Long id) {

                if (retryCount >= retryLimit) {
                    throw new IllegalStateException("Retry limit exceeded");
                }

                retryCount++;

                return getById(id);
            }
        }

        Fetcher fetcher = new Fetcher();

        return fetcher::fetch;
    }

    // Anonymous class
    public Runnable createLogger(String message) {

        return new Runnable() {

            @Override
            public void run() {
                System.out.println(
                    APPLICATION_NAME + ": " + message
                );
            }
        };
    }

    // Nested lambda expressions and method references
    public Map<UserRole, List<String>> groupUsers(List<UserDTO> users) {

        return users.stream()
            .filter(Objects::nonNull)
            .collect(Collectors.groupingBy(
                UserDTO::role,
                Collectors.mapping(
                    UserDTO::name,
                    Collectors.toList()
                )
            ));
    }

    // Switch expression and pattern matching
    public String describeRole(UserRole role) {

        return switch (role) {
            case ADMIN -> "Full access";
            case DEVELOPER -> "Development access";
            case VIEWER -> "Read-only access";
        };
    }

    // Nested loops and conditional complexity
    public void processUsers(List<UserDTO> users) {

        for (UserDTO user : users) {

            if (user == null) {
                continue;
            }

            if (user.role() == UserRole.ADMIN) {
                System.out.println("Admin: " + user.name());

            } else if (user.role() == UserRole.DEVELOPER) {
                System.out.println("Developer: " + user.name());

            } else {
                System.out.println("Viewer: " + user.name());
            }

            for (String part : user.name().split(" ")) {
                System.out.println(part);
            }
        }
    }

    // Optional, streams and method references
    public Optional<UserDTO> findHighestPrivilege(List<UserDTO> users) {

        return users.stream()
            .filter(Objects::nonNull)
            .max(Comparator.comparingInt(
                user -> user.role().getLevel()
            ));
    }

    // Main method
    public static void main(String[] args) {

        System.out.println("Starting " + APPLICATION_NAME);

        List<UserDTO> users = Arrays.asList(
            new UserDTO(1L, "Alice Smith", "alice@example.com", UserRole.ADMIN),
            new UserDTO(2L, "Bob Jones", "bob@example.com", UserRole.DEVELOPER),
            new UserDTO(3L, "Charlie Brown", "charlie@example.com", UserRole.VIEWER)
        );

        users.forEach(user ->
            System.out.println(user.name())
        );

        int maximum = max(10, 20);
        int minimum = min(10, 20);

        System.out.println(maximum + minimum);
    }
}
