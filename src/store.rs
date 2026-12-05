//! Redis is the source of truth. Short codes are string keys and URLs are their values.
use std::{
    future::Future,
    hash::{DefaultHasher, Hash, Hasher},
    sync::{
        Arc,
        atomic::{AtomicU64, AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};

use moka::{Expiry, future::Cache};
use redis::{
    IntoConnectionInfo,
    aio::{ConnectionManager, ConnectionManagerConfig},
};
use serde::Serialize;
use tokio::sync::{RwLock, Semaphore};

use crate::config::Config;

// A single atomic read avoids mixing an old URL with the lifetime of a newly reused key.
// EVALSHA normally costs one round trip; redis::Script handles NOSCRIPT after a restart.
const RESOLVE: &str = "local u = redis.call('GET', KEYS[1]); if not u then return {false, -2} end; return {u, redis.call('PTTL', KEYS[1])}";

#[derive(Clone, Copy, Debug, thiserror::Error)]
pub enum StoreError {
    #[error("Redis is unavailable")]
    Unavailable,
    #[error("Redis request timed out")]
    Timeout,
    #[error("Redis request capacity reached")]
    Busy,
    #[error("stored redirect is invalid")]
    InvalidValue,
}

#[derive(Clone)]
struct CachedMapping {
    url: Option<Arc<str>>,
    expires_at: Instant,
}

struct MappingExpiry;

impl Expiry<Arc<str>, CachedMapping> for MappingExpiry {
    fn expire_after_create(
        &self,
        _: &Arc<str>,
        value: &CachedMapping,
        now: Instant,
    ) -> Option<Duration> {
        Some(value.expires_at.saturating_duration_since(now))
    }

    fn expire_after_update(
        &self,
        _: &Arc<str>,
        value: &CachedMapping,
        now: Instant,
        _: Option<Duration>,
    ) -> Option<Duration> {
        Some(value.expires_at.saturating_duration_since(now))
    }
}

#[derive(Serialize)]
pub struct StoreStats {
    pub cache_hits: u64,
    pub redis_requests: u64,
    pub redis_errors: u64,
    pub redis_rejected: u64,
}

pub struct RedisStore {
    connections: Vec<ConnectionManager>,
    next: AtomicUsize,
    in_flight: Semaphore,
    timeout: Duration,
    cache: Option<Cache<Arc<str>, CachedMapping>>,
    cache_ttl: Duration,
    negative_ttl: Duration,
    script: redis::Script,
    cache_hits: AtomicU64,
    redis_requests: AtomicU64,
    redis_errors: AtomicU64,
    redis_rejected: AtomicU64,
    // Only misses and writes take these locks; hot cached reads stay lock-free at this layer.
    // Bounded stripes prevent unbounded per-key mutex allocation under random-key traffic.
    cache_order: Box<[RwLock<()>]>,
}

impl RedisStore {
    pub async fn connect(config: &Config) -> Result<Self, StoreError> {
        let timeout = Duration::from_millis(config.redis_timeout_ms);
        let info = config
            .redis_url
            .as_str()
            .into_connection_info()
            .map_err(|_| StoreError::Unavailable)?;
        let settings = info
            .redis_settings()
            .clone()
            .set_db(i64::from(config.redis_db));
        let client = redis::Client::open(info.set_redis_settings(settings))
            .map_err(|_| StoreError::Unavailable)?;
        let manager_config = ConnectionManagerConfig::new()
            .set_connection_timeout(Some(timeout))
            .set_response_timeout(Some(timeout))
            .set_number_of_retries(2)
            .set_min_delay(Duration::from_millis(50))
            .set_max_delay(Duration::from_millis(250))
            .set_pipeline_buffer_size(256)
            .set_concurrency_limit(config.redis_max_inflight);
        let mut connections = Vec::with_capacity(config.redis_connections);
        for _ in 0..config.redis_connections {
            // Bound startup as well as individual Redis operations. Reconnect preserves SELECT.
            let connection = tokio::time::timeout(
                timeout.saturating_mul(3),
                ConnectionManager::new_with_config(client.clone(), manager_config.clone()),
            )
            .await
            .map_err(|_| StoreError::Timeout)?
            .map_err(|_| StoreError::Unavailable)?;
            connections.push(connection);
        }
        let cache = (config.cache_capacity > 0 && config.cache_ttl_secs > 0).then(|| {
            Cache::builder()
                .max_capacity(config.cache_capacity)
                .expire_after(MappingExpiry)
                .build()
        });
        let store = Self {
            connections,
            next: AtomicUsize::new(0),
            in_flight: Semaphore::new(config.redis_max_inflight),
            timeout,
            cache,
            cache_ttl: Duration::from_secs(config.cache_ttl_secs),
            negative_ttl: Duration::from_millis(config.negative_cache_ttl_ms),
            script: redis::Script::new(RESOLVE),
            cache_hits: AtomicU64::new(0),
            redis_requests: AtomicU64::new(0),
            redis_errors: AtomicU64::new(0),
            redis_rejected: AtomicU64::new(0),
            cache_order: (0..1024).map(|_| RwLock::new(())).collect(),
        };
        store.ping().await?;
        Ok(store)
    }

    fn connection(&self) -> ConnectionManager {
        self.connections[self.next.fetch_add(1, Ordering::Relaxed) % self.connections.len()].clone()
    }

    fn cache_lock(&self, key: &str) -> &RwLock<()> {
        let mut hash = DefaultHasher::new();
        key.hash(&mut hash);
        &self.cache_order[hash.finish() as usize % self.cache_order.len()]
    }

    async fn execute<T>(
        &self,
        operation: impl Future<Output = redis::RedisResult<T>>,
    ) -> Result<T, StoreError> {
        // Fail quickly instead of allowing an unbounded Redis queue to exhaust process memory.
        let _permit = self.in_flight.try_acquire().map_err(|_| {
            self.redis_rejected.fetch_add(1, Ordering::Relaxed);
            StoreError::Busy
        })?;
        self.redis_requests.fetch_add(1, Ordering::Relaxed);
        match tokio::time::timeout(self.timeout, operation).await {
            Ok(Ok(value)) => Ok(value),
            Ok(Err(_)) => {
                self.redis_errors.fetch_add(1, Ordering::Relaxed);
                Err(StoreError::Unavailable)
            }
            Err(_) => {
                self.redis_errors.fetch_add(1, Ordering::Relaxed);
                Err(StoreError::Timeout)
            }
        }
    }

    /// SET NX [PX] is atomic across every application replica. An uncertain write is never
    /// replayed. `ttl: None` stores a permanent mapping.
    pub async fn claim(
        &self,
        key: &str,
        url: &str,
        ttl: Option<Duration>,
    ) -> Result<bool, StoreError> {
        if ttl.is_some_and(|ttl| ttl.is_zero()) || !valid_target(url) {
            return Err(StoreError::InvalidValue);
        }
        let ttl_ms = ttl
            .map(|ttl| u64::try_from(ttl.as_millis()))
            .transpose()
            .map_err(|_| StoreError::InvalidValue)?;
        // Keep an older in-flight miss (including a negative result) from overwriting the
        // positive cache entry after this creation has returned successfully.
        let _cache_order = if self.cache.is_some() {
            Some(self.cache_lock(key).write().await)
        } else {
            None
        };
        let mut connection = self.connection();
        let started = Instant::now();
        let mut command = redis::cmd("SET");
        command.arg(key).arg(url).arg("NX");
        if let Some(ttl_ms) = ttl_ms {
            command.arg("PX").arg(ttl_ms.max(1));
        }
        let result: Option<String> = self.execute(command.query_async(&mut connection)).await?;
        if result.is_some() {
            if let Some(cache) = &self.cache {
                cache
                    .insert(
                        Arc::from(key),
                        CachedMapping {
                            url: Some(Arc::from(url)),
                            expires_at: started
                                + ttl.map_or(self.cache_ttl, |ttl| ttl.min(self.cache_ttl)),
                        },
                    )
                    .await;
            }
            Ok(true)
        } else {
            Ok(false)
        }
    }

    async fn load(&self, key: &str) -> Result<CachedMapping, StoreError> {
        let started = Instant::now();
        let mut connection = self.connection();
        let (value, pttl): (Option<String>, i64) = self
            .execute(self.script.key(key).invoke_async(&mut connection))
            .await?;
        let Some(value) = value else {
            return Ok(CachedMapping {
                url: None,
                expires_at: started + self.negative_ttl,
            });
        };
        let Some(ttl) = cache_lifetime(pttl, self.cache_ttl) else {
            return Ok(CachedMapping {
                url: None,
                expires_at: started + self.negative_ttl,
            });
        };
        if !valid_target(&value) {
            return Err(StoreError::InvalidValue);
        }
        // A key can expire while its reply is on the wire. Never extend its lifetime in cache.
        let expires_at = started + ttl;
        Ok(CachedMapping {
            url: (Instant::now() < expires_at).then(|| Arc::from(value)),
            expires_at,
        })
    }

    pub async fn resolve(&self, key: &str) -> Result<Option<Arc<str>>, StoreError> {
        let Some(cache) = &self.cache else {
            // Cache disabled: still enforce Redis TTL but do not apply a zero cache lifetime.
            let mut connection = self.connection();
            let started = Instant::now();
            let (url, ttl): (Option<String>, i64) = self
                .execute(self.script.key(key).invoke_async(&mut connection))
                .await?;
            return match (url, ttl) {
                (Some(_), ttl)
                    if ttl > 0 && started.elapsed() >= Duration::from_millis(ttl as u64) =>
                {
                    Ok(None)
                }
                (Some(url), -1 | 1..) if valid_target(&url) => Ok(Some(Arc::from(url))),
                (Some(_), -1 | 1..) => Err(StoreError::InvalidValue),
                _ => Ok(None),
            };
        };
        if let Some(entry) = cache.get(key).await {
            if Instant::now() < entry.expires_at {
                self.cache_hits.fetch_add(1, Ordering::Relaxed);
                return Ok(entry.url);
            }
            cache.invalidate(key).await;
        }
        let _cache_order = self.cache_lock(key).read().await;
        // Moka coalesces concurrent misses for one short key into one Redis lookup per process.
        let entry = cache
            .try_get_with(Arc::from(key), self.load(key))
            .await
            .map_err(|error| *error)?;
        if Instant::now() >= entry.expires_at && entry.url.is_some() {
            cache.invalidate(key).await;
            return Ok(None);
        }
        Ok(entry.url)
    }

    pub async fn ping(&self) -> Result<(), StoreError> {
        let mut connection = self.connection();
        let _: String = self
            .execute(redis::cmd("PING").query_async(&mut connection))
            .await?;
        Ok(())
    }

    /// Best effort: `None` when CONFIG is unavailable (common on managed Redis).
    /// Bypasses `execute` so a refused CONFIG is not counted as a Redis error.
    pub async fn persistence_enabled(&self) -> Option<bool> {
        let mut values = Vec::with_capacity(2);
        for name in ["appendonly", "save"] {
            let mut connection = self.connection();
            let reply: Vec<String> = tokio::time::timeout(
                self.timeout,
                redis::cmd("CONFIG")
                    .arg("GET")
                    .arg(name)
                    .query_async(&mut connection),
            )
            .await
            .ok()?
            .ok()?;
            values.push(reply.into_iter().nth(1)?);
        }
        Some(persistence_on(&values[0], &values[1]))
    }

    pub fn stats(&self) -> StoreStats {
        StoreStats {
            cache_hits: self.cache_hits.load(Ordering::Relaxed),
            redis_requests: self.redis_requests.load(Ordering::Relaxed),
            redis_errors: self.redis_errors.load(Ordering::Relaxed),
            redis_rejected: self.redis_rejected.load(Ordering::Relaxed),
        }
    }
}

fn cache_lifetime(pttl: i64, max: Duration) -> Option<Duration> {
    match pttl {
        -1 => Some(max),
        1.. => Some(Duration::from_millis(pttl as u64).min(max)),
        _ => None,
    }
}

/// AOF on, or any RDB `save` rule configured.
fn persistence_on(appendonly: &str, save: &str) -> bool {
    appendonly.eq_ignore_ascii_case("yes") || !save.trim().is_empty()
}

fn valid_target(value: &str) -> bool {
    !value.chars().any(char::is_control)
        && url::Url::parse(value)
            .is_ok_and(|url| matches!(url.scheme(), "http" | "https") && url.host_str().is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lifetimes_never_extend_redis_expiration() {
        let cap = Duration::from_secs(30);
        assert_eq!(cache_lifetime(-1, cap), Some(cap));
        assert_eq!(cache_lifetime(-2, cap), None);
        assert_eq!(cache_lifetime(0, cap), None);
        assert_eq!(cache_lifetime(11, cap), Some(Duration::from_millis(11)));
        assert_eq!(cache_lifetime(90_000, cap), Some(cap));
    }

    #[tokio::test]
    async fn cache_entries_expire_individually_and_updates_reset_expiry() {
        let cache = Cache::builder()
            .max_capacity(32)
            .expire_after(MappingExpiry)
            .build();
        let key: Arc<str> = Arc::from("old-key");
        cache
            .insert(
                key.clone(),
                CachedMapping {
                    url: Some(Arc::from("https://example.com")),
                    expires_at: Instant::now() + Duration::from_millis(35),
                },
            )
            .await;
        assert!(cache.get(&key).await.is_some());
        tokio::time::sleep(Duration::from_millis(65)).await;
        assert!(cache.get(&key).await.is_none());
        cache
            .insert(
                key.clone(),
                CachedMapping {
                    url: None,
                    expires_at: Instant::now() + Duration::from_secs(1),
                },
            )
            .await;
        cache
            .insert(
                key.clone(),
                CachedMapping {
                    url: None,
                    expires_at: Instant::now() + Duration::from_millis(10),
                },
            )
            .await;
        tokio::time::sleep(Duration::from_millis(35)).await;
        assert!(cache.get(&key).await.is_none());
    }

    #[test]
    fn persistence_requires_aof_or_an_rdb_save_rule() {
        assert!(persistence_on("yes", ""));
        assert!(persistence_on("no", "3600 1 300 100 60 10000"));
        assert!(!persistence_on("no", ""));
        assert!(!persistence_on("no", "  "));
    }

    #[test]
    fn legacy_targets_cannot_inject_headers_or_change_scheme() {
        assert!(valid_target("https://example.com/subscribe?token=a%2Fb"));
        assert!(!valid_target("javascript:alert(1)"));
        assert!(!valid_target("https://example.com/\r\nLocation: evil"));
    }
}
