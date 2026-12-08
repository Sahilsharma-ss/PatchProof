// ============================================================
// 1. IMPORTS
// ============================================================

import axios, { AxiosResponse } from "axios";
import type { EventEmitter } from "events";
import { createHash } from "crypto";

// ============================================================
// 2. ENUMS AND TYPE ALIASES
// ============================================================

export enum UserRole {
    ADMIN = "ADMIN",
    MODERATOR = "MODERATOR",
    USER = "USER"
}

export enum AccountStatus {
    ACTIVE = "ACTIVE",
    INACTIVE = "INACTIVE",
    SUSPENDED = "SUSPENDED"
}

export type UserId = string | number;

export type ApiResponse<T> = {
    success: boolean;
    data: T;
    message?: string;
    timestamp: number;
};

export type Nullable<T> = T | null;

export type PartialUser = Partial<User>;

export type UserSummary = Pick<User, "id" | "name" | "email">;

export type UserWithoutPassword = Omit<User, "password">;

export type UserRecord = Record<string, User>;

export type StatusMap<T> = {
    [K in keyof T]?: boolean;
};

export type ExtractArrayType<T> =
    T extends Array<infer U> ? U : never;

// ============================================================
// 3. INTERFACES
// ============================================================

export interface BaseEntity {
    id: UserId;
    createdAt: Date;
    updatedAt?: Date;
}

export interface ContactInformation {
    email: string;
    phone?: string;
    address?: {
        city: string;
        country: string;
        postalCode?: string;
    };
}

export interface User extends BaseEntity, ContactInformation {
    name: string;
    password: string;
    role: UserRole;
    status: AccountStatus;
    metadata?: Record<string, unknown>;
}

export interface Repository<T extends BaseEntity> {
    findById(id: UserId): Promise<T | null>;
    findAll(): Promise<T[]>;
    save(entity: T): Promise<T>;
    delete(id: UserId): Promise<boolean>;
}

export interface Logger {
    log(message: string, context?: Record<string, unknown>): void;
    error(message: string, error?: Error): void;
}

// ============================================================
// 4. DECORATORS
// ============================================================

function LogExecution(): MethodDecorator {
    return (_target, propertyKey, descriptor) => {
        const originalMethod = descriptor.value as Function;

        descriptor.value = function (...args: unknown[]) {
            console.log(`Executing ${String(propertyKey)}`);
            return originalMethod.apply(this, args);
        };

        return descriptor;
    };
}

function ValidateInput(): MethodDecorator {
    return (_target, _propertyKey, descriptor) => {
        return descriptor;
    };
}

// ============================================================
// 5. GLOBAL VARIABLES AND CONSTANTS
// ============================================================

const MAX_RETRIES: number = 3;
const API_BASE_URL: string = "https://api.example.com";
const DEFAULT_TIMEOUT = 5000;

let activeRequests: number = 0;

const userCache: Map<UserId, User> = new Map();

const DEFAULT_CONFIG = {
    timeout: DEFAULT_TIMEOUT,
    retries: MAX_RETRIES,
    headers: {
        "Content-Type": "application/json"
    }
} as const;

// ============================================================
// 6. GENERIC UTILITY FUNCTIONS
// ============================================================

export function identity<T>(value: T): T {
    return value;
}

export function getProperty<T, K extends keyof T>(
    object: T,
    key: K
): T[K] {
    return object[key];
}

export function groupBy<T, K extends string | number>(
    items: T[],
    selector: (item: T) => K
): Record<K, T[]> {
    return items.reduce((groups, item) => {
        const key = selector(item);

        (groups[key] ??= []).push(item);

        return groups;
    }, {} as Record<K, T[]>);
}

export function isUser(value: unknown): value is User {
    return (
        typeof value === "object" &&
        value !== null &&
        "id" in value &&
        "email" in value
    );
}

export function calculateBackoff(
    attempt: number,
    baseDelay: number = 1000
): number {
    return Math.min(baseDelay * Math.pow(2, attempt), 30000);
}

// ============================================================
// 7. ABSTRACT CLASS AND INHERITANCE
// ============================================================

export abstract class BaseService<T extends BaseEntity> {

    protected readonly serviceName: string;

    protected config: typeof DEFAULT_CONFIG;

    private initialized: boolean = false;

    constructor(
        serviceName: string,
        config: Partial<typeof DEFAULT_CONFIG> = {}
    ) {
        this.serviceName = serviceName;

        this.config = {
            ...DEFAULT_CONFIG,
            ...config
        };

        this.initialized = true;
    }

    abstract findById(id: UserId): Promise<T | null>;

    public isInitialized(): boolean {
        return this.initialized;
    }

    protected log(message: string): void {
        console.log(`[${this.serviceName}] ${message}`);
    }

    get serviceIdentifier(): string {
        return this.serviceName;
    }
}

// ============================================================
// 8. GENERIC REPOSITORY IMPLEMENTATION
// ============================================================

export class UserRepository implements Repository<User> {

    private readonly storage: Map<UserId, User> = new Map();

    async findById(id: UserId): Promise<User | null> {
        return this.storage.get(id) ?? null;
    }

    async findAll(): Promise<User[]> {
        return Array.from(this.storage.values());
    }

    async save(entity: User): Promise<User> {
        this.storage.set(entity.id, entity);
        return entity;
    }

    async delete(id: UserId): Promise<boolean> {
        return this.storage.delete(id);
    }

    async findByRole(role: UserRole): Promise<User[]> {
        return (await this.findAll()).filter(
            user => user.role === role
        );
    }
}

// ============================================================
// 9. USER SERVICE WITH ADVANCED TYPESCRIPT FEATURES
// ============================================================

export class UserService extends BaseService<User> {

    private readonly repository: Repository<User>;

    private readonly apiKey: string;

    private retryCount = 0;

    constructor(
        apiKey: string,
        repository: Repository<User>,
        config: Partial<typeof DEFAULT_CONFIG> = {}
    ) {
        super("UserService", config);

        this.apiKey = apiKey;
        this.repository = repository;
    }

    @LogExecution()
    @ValidateInput()
    async findById(id: UserId): Promise<User | null> {

        const cachedUser = userCache.get(id);

        if (cachedUser) {
            return cachedUser;
        }

        const user = await this.repository.findById(id);

        if (user) {
            userCache.set(id, user);
        }

        return user;
    }

    async createUser(
        input: Omit<User, "createdAt" | "updatedAt">
    ): Promise<ApiResponse<User>> {

        const user: User = {
            ...input,
            createdAt: new Date()
        };

        const savedUser = await this.repository.save(user);

        return {
            success: true,
            data: savedUser,
            timestamp: Date.now()
        };
    }

    async updateUser(
        id: UserId,
        updates: Partial<User>
    ): Promise<User | null> {

        const existingUser = await this.findById(id);

        if (!existingUser) {
            return null;
        }

        const updatedUser: User = {
            ...existingUser,
            ...updates,
            updatedAt: new Date()
        };

        return this.repository.save(updatedUser);
    }

    async fetchFromApi(
        id: UserId,
        options: {
            timeout?: number;
            includeProfile?: boolean;
        } = {}
    ): Promise<User | null> {

        const {
            timeout = 5000,
            includeProfile = false,
            ...remainingOptions
        } = options;

        try {
            const response: AxiosResponse<ApiResponse<User>> =
                await axios.get(
                    `${API_BASE_URL}/users/${id}`,
                    {
                        timeout,
                        headers: {
                            Authorization: `Bearer ${this.apiKey}`
                        },
                        ...remainingOptions
                    }
                );

            const user = response.data.data;

            if (includeProfile) {
                await this.fetchProfile(user.id);
            }

            return user;

        } catch (error: unknown) {

            if (error instanceof Error) {
                this.log(error.message);
            }

            throw error;
        }
    }

    @LogExecution()
    private async fetchProfile(id: UserId): Promise<void> {

        await axios.get(
            `${API_BASE_URL}/users/${id}/profile`
        );
    }

    // Function overloads

    findUser(value: number): Promise<User | null>;

    findUser(value: string): Promise<User | null>;

    async findUser(value: UserId): Promise<User | null> {
        return this.findById(value);
    }

    // Rest parameters

    logEvents(
        eventName: string,
        ...details: unknown[]
    ): void {
        console.log(eventName, ...details);
    }

    // Recursive function

    calculateNestedCount(
        users: User[],
        depth: number = 0
    ): number {

        if (depth > 5 || users.length === 0) {
            return 0;
        }

        return users.reduce(
            (total, user) => total + 1,
            0
        );
    }
}

// ============================================================
// 10. CLOSURES AND HIGHER-ORDER FUNCTIONS
// ============================================================

export function createRetryHandler(
    maxRetries: number = MAX_RETRIES
): (operation: () => Promise<unknown>) => Promise<unknown> {

    let retryCount = 0;

    return async function executeRetry(
        operation: () => Promise<unknown>
    ): Promise<unknown> {

        try {
            return await operation();

        } catch (error) {

            if (retryCount >= maxRetries) {
                throw error;
            }

            retryCount++;

            await new Promise(resolve =>
                setTimeout(resolve, calculateBackoff(retryCount))
            );

            return executeRetry(operation);
        }
    };
}

export function createUserFilter(
    role: UserRole
): (user: User) => boolean {

    const requiredRole = role;

    return (user: User): boolean => {
        return user.role === requiredRole &&
            user.status === AccountStatus.ACTIVE;
    };
}

// ============================================================
// 11. CONDITIONAL AND MAPPED TYPES
// ============================================================

export type AsyncReturnType<T extends (...args: any[]) => any> =
    T extends (...args: any[]) => Promise<infer R>
        ? R
        : never;

export type ReadonlyDeep<T> = {
    readonly [K in keyof T]:
        T[K] extends object
            ? ReadonlyDeep<T[K]>
            : T[K];
};

export type RequiredFields<T, K extends keyof T> =
    T & Required<Pick<T, K>>;

export type EventHandler<T> = {
    [K in keyof T as `on${Capitalize<string & K>}`]?: (
        value: T[K]
    ) => void;
};

// ============================================================
// 12. ADVANCED CALLBACKS AND COLLECTION OPERATIONS
// ============================================================

export function processUsers(
    users: User[],
    transformer: (user: User) => UserSummary
): UserSummary[] {

    return users
        .filter(user => user.status === AccountStatus.ACTIVE)
        .map(user => transformer(user))
        .sort((a, b) => a.name.localeCompare(b.name));
}

export async function fetchMultipleUsers(
    ids: UserId[],
    service: UserService
): Promise<(User | null)[]> {

    const requests = ids.map(async id => {
        return service.findById(id);
    });

    return Promise.all(requests);
}

// ============================================================
// 13. NAMESPACE AND NESTED TYPES
// ============================================================

export namespace UserUtilities {

    export interface ValidationResult {
        valid: boolean;
        errors: string[];
    }

    export function validate(user: Partial<User>): ValidationResult {

        const errors: string[] = [];

        if (!user.email) {
            errors.push("Email is required");
        }

        if (!user.name) {
            errors.push("Name is required");
        }

        return {
            valid: errors.length === 0,
            errors
        };
    }

    export const normalizeEmail = (email: string): string => {
        return email.trim().toLowerCase();
    };
}

// ============================================================
// 14. TYPE ASSERTIONS AND OPTIONAL CHAINING
// ============================================================

export function getUserCity(user: User): string {

    const city = user.metadata?.address?.toString();

    return city ?? "Unknown";
}

export function parseUser(value: unknown): User | null {

    const candidate = value as Partial<User>;

    if (!candidate.id || !candidate.email) {
        return null;
    }

    return candidate as User;
}

// ============================================================
// 15. APPLICATION INITIALIZATION
// ============================================================

export async function initializeApplication(
    apiKey: string
): Promise<void> {

    const repository = new UserRepository();

    const service = new UserService(
        apiKey,
        repository,
        {
            timeout: 7000,
            retries: 5
        }
    );

    const userIds: UserId[] = [101, 102, 103];

    const users = await fetchMultipleUsers(
        userIds,
        service
    );

    const activeUsers = users.filter(
        (user): user is User => user !== null
    );

    const summaries = processUsers(
        activeUsers,
        user => ({
            id: user.id,
            name: user.name,
            email: user.email
        })
    );

    console.log(summaries);

    service.logEvents(
        "APPLICATION_INITIALIZED",
        { userCount: summaries.length },
        new Date()
    );
}

// ============================================================
// 16. ERROR HANDLING
// ============================================================

export function handleApplicationError(
    error: unknown,
    context: Record<string, unknown> = {}
): void {

    if (error instanceof Error) {

        const {
            message,
            stack
        } = error;

        console.error({
            message,
            stack,
            context,
            timestamp: new Date().toISOString()
        });

    } else {
        console.error("Unknown application error", error);
    }
}

// ============================================================
// 17. MODULE-LEVEL EXECUTION
// ============================================================

const applicationHash = createHash("sha256")
    .update(API_BASE_URL)
    .digest("hex");

console.log("Application hash:", applicationHash);
console.log("Active requests:", activeRequests);

