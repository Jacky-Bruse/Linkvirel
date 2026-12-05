use std::{
    net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr},
    process::ExitCode,
    sync::Arc,
    time::Duration,
};

use linkvirel::{AppState, config::Config, http, store::RedisStore};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tracing_subscriber::EnvFilter;

#[tokio::main]
async fn main() -> ExitCode {
    let loaded = match Config::load() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("Linkvirel configuration error: {error}");
            return ExitCode::FAILURE;
        }
    };
    let filter = match EnvFilter::try_new(&loaded.config.log_filter) {
        Ok(filter) => filter,
        Err(_) => {
            eprintln!("Linkvirel configuration error: invalid log_filter");
            return ExitCode::FAILURE;
        }
    };
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .init();
    if loaded.created {
        tracing::info!(config = %loaded.source.display(), "created initial configuration; edit this file to configure Linkvirel");
    }
    if loaded.init_only || loaded.check_only {
        println!(
            "Linkvirel configuration is valid: {}",
            loaded.source.display()
        );
        return ExitCode::SUCCESS;
    }
    if loaded.healthcheck {
        return match healthcheck(loaded.config.listen).await {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("Linkvirel healthcheck failed: {error}");
                ExitCode::FAILURE
            }
        };
    }
    tracing::info!(config = %loaded.source.display(), "loaded configuration");
    match run(loaded.config).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            tracing::error!("{error}");
            ExitCode::FAILURE
        }
    }
}

async fn run(config: Config) -> Result<(), String> {
    let store = RedisStore::connect(&config).await.map_err(|error| {
        format!(
            "Redis startup check failed: {error}; check redis_host, redis_port, redis_password and redis_db in the configuration"
        )
    })?;
    if store.persistence_enabled().await == Some(false) {
        tracing::warn!(
            "Redis persistence is disabled (appendonly=no and no save rules); every short link will be lost when Redis restarts"
        );
    }
    let listener = tokio::net::TcpListener::bind(config.listen)
        .await
        .map_err(|error| format!("cannot bind HTTP listener: {error}"))?;
    tracing::info!(listen = %config.listen, redis_db = config.redis_db, redis_connections = config.redis_connections, cache_capacity = config.cache_capacity, cors_enabled = config.cors_enabled, "Linkvirel started");
    let app = http::router(AppState {
        config: Arc::new(config),
        store: Arc::new(store),
    });
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
        .map_err(|error| format!("HTTP server failed: {error}"))
}

/// Uses the same parsed JSON/dotenv file as normal startup, without contacting Redis.
/// This keeps container health checks correct for custom ports and IPv4/IPv6 binds.
async fn healthcheck(mut address: SocketAddr) -> Result<(), &'static str> {
    if address.ip().is_unspecified() {
        address.set_ip(match address.ip() {
            IpAddr::V4(_) => IpAddr::V4(Ipv4Addr::LOCALHOST),
            IpAddr::V6(_) => IpAddr::V6(Ipv6Addr::LOCALHOST),
        });
    }
    tokio::time::timeout(Duration::from_secs(2), async {
        let mut stream = tokio::net::TcpStream::connect(address)
            .await
            .map_err(|_| "cannot connect to local listener")?;
        stream
            .write_all(b"GET /api/healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            .await
            .map_err(|_| "cannot send health request")?;
        let mut buffer = [0u8; 64];
        let mut length = 0;
        loop {
            if length == buffer.len() {
                return Err("invalid HTTP status line");
            }
            let read = stream
                .read(&mut buffer[length..])
                .await
                .map_err(|_| "cannot read health response")?;
            if read == 0 {
                return Err("incomplete health response");
            }
            length += read;
            if buffer[..length].contains(&b'\n') {
                break;
            }
        }
        if buffer[..length].starts_with(b"HTTP/1.1 200 ")
            || buffer[..length].starts_with(b"HTTP/1.0 200 ")
        {
            Ok(())
        } else {
            Err("local listener is not healthy")
        }
    })
    .await
    .map_err(|_| "health request timed out")?
}

async fn shutdown_signal() {
    #[cfg(unix)]
    {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut terminate) => {
                tokio::select! {
                    _ = tokio::signal::ctrl_c() => {},
                    _ = terminate.recv() => {},
                }
            }
            Err(_) => {
                let _ = tokio::signal::ctrl_c().await;
            }
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
    tracing::info!("shutdown requested; draining HTTP requests");
    tokio::spawn(async {
        tokio::time::sleep(Duration::from_secs(30)).await;
        std::process::exit(0);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn healthcheck_supports_split_status_line_and_unspecified_bind() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let task = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = [0; 256];
            let _ = stream.read(&mut request).await.unwrap();
            stream.write_all(b"HTTP/1.1 2").await.unwrap();
            tokio::task::yield_now().await;
            stream
                .write_all(b"00 OK\r\nContent-Length: 0\r\n\r\n")
                .await
                .unwrap();
        });
        assert!(healthcheck(([0, 0, 0, 0], port).into()).await.is_ok());
        task.await.unwrap();
    }

    #[tokio::test]
    async fn healthcheck_rejects_non_success() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let task = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = [0; 256];
            let _ = stream.read(&mut request).await.unwrap();
            stream
                .write_all(b"HTTP/1.1 503 Service Unavailable\r\n\r\n")
                .await
                .unwrap();
        });
        assert!(healthcheck(address).await.is_err());
        task.await.unwrap();
    }
}
