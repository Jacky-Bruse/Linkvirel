pub mod config;
pub mod http;
pub mod store;

use config::Config;
use std::sync::Arc;
use store::RedisStore;

#[derive(Clone)]
pub struct AppState {
    pub config: Arc<Config>,
    pub store: Arc<RedisStore>,
}
