import axios from "axios";
import { EventEmitter } from "events";

export const MAX_RETRIES = 3;
export const API_BASE_URL = "https://api.example.com";

let activeConnections = 0;
let requestCache = new Map();

const DEFAULT_CONFIG = {
    timeout: 5000,
    retries: MAX_RETRIES,
    headers: {
        "Content-Type": "application/json"
    }
};

// Utility function
export function calculateBackoff(attempt, baseDelay = 1000) {
    return baseDelay * Math.pow(2, attempt);
}

// Arrow function
export const normalizeUser = (user) => {
    const { id, name, email = "unknown@example.com" } = user;

    return {
        userId: id,
        fullName: name.trim(),
        email
    };
};

// Higher-order function returning a closure
export function createRetryHandler(maxRetries = MAX_RETRIES) {
    let retryCount = 0;

    return function executeRetry(operation) {
        if (retryCount >= maxRetries) {
            throw new Error("Maximum retry attempts exceeded");
        }

        retryCount++;

        return operation(retryCount);
    };
}

// Base class
export class BaseService extends EventEmitter {
    constructor(serviceName, config = {}) {
        super();

        this.serviceName = serviceName;
        this.config = {
            ...DEFAULT_CONFIG,
            ...config
        };

        this.initialized = false;
    }

    initialize() {
        this.initialized = true;
        this.emit("initialized", this.serviceName);
    }

    getServiceName() {
        return this.serviceName;
    }
}

// Inherited class
export class UserService extends BaseService {
    constructor(apiKey, config = {}) {
        super("UserService", config);

        this.apiKey = apiKey;
        this.users = new Map();
        this.retryHandler = createRetryHandler();
    }

    // Async method with destructured parameters
    async fetchUser({
        userId,
        includeProfile = false
    }) {
        if (!this.initialized) {
            throw new Error("Service not initialized");
        }

        const cachedUser = this.users.get(userId);

        if (cachedUser) {
            return cachedUser;
        }

        try {
            const response = await axios.get(
                `${API_BASE_URL}/users/${userId}`,
                {
                    timeout: this.config.timeout,
                    headers: {
                        Authorization: `Bearer ${this.apiKey}`
                    }
                }
            );

            const user = normalizeUser(response.data);

            if (includeProfile) {
                user.profile = await this.fetchProfile(userId);
            }

            this.users.set(userId, user);

            this.emit("userFetched", user);

            return user;

        } catch (error) {
            console.error("Failed to fetch user:", error.message);

            throw new Error(
                `Unable to fetch user ${userId}: ${error.message}`
            );
        }
    }

    async fetchProfile(userId) {
        const response = await axios.get(
            `${API_BASE_URL}/users/${userId}/profile`
        );

        return response.data;
    }

    // Method using callbacks and array operations
    filterActiveUsers(users, predicate = (user) => user.active) {
        return users
            .filter(predicate)
            .map(({ id, name }) => ({
                id,
                name: name.toUpperCase()
            }));
    }

    // Method with rest parameters
    logEvents(eventName, ...details) {
        this.emit(eventName, ...details);
    }
}

// Factory function
export function createUserService(apiKey, options = {}) {
    const {
        timeout = 3000,
        retries = 2,
        ...remainingOptions
    } = options;

    return new UserService(apiKey, {
        timeout,
        retries,
        ...remainingOptions
    });
}

// Higher-order array processing function
export const processUsers = (users, transformer) => {
    return users
        .filter(user => user !== null)
        .map(transformer)
        .reduce((result, user) => {
            result[user.userId] = user;
            return result;
        }, {});
};

// Async function with Promise.all
export async function fetchMultipleUsers(userIds, service) {
    const requests = userIds.map(userId =>
        service.fetchUser({ userId })
    );

    try {
        return await Promise.all(requests);
    } catch (error) {
        console.error("Batch request failed:", error);
        throw error;
    }
}

// Recursive function
export function calculateNestedTotal(items) {
    return items.reduce((total, item) => {
        const childTotal = item.children
            ? calculateNestedTotal(item.children)
            : 0;

        return total + item.price + childTotal;
    }, 0);
}

// Main orchestration function
export async function initializeApplication(apiKey) {
    const service = createUserService(apiKey, {
        timeout: 7000,
        retries: 5
    });

    service.on("userFetched", user => {
        console.log("User fetched:", user.userId);
    });

    service.initialize();

    const userIds = [101, 102, 103];

    const users = await fetchMultipleUsers(userIds, service);

    const processedUsers = processUsers(
        users,
        normalizeUser
    );

    return {
        service,
        users: processedUsers,
        totalUsers: users.length
    };
}

// Global error handler
export function handleApplicationError(error, context = {}) {
    const { message, stack } = error;

    console.error({
        message,
        stack,
        context,
        timestamp: new Date().toISOString()
    });
}
