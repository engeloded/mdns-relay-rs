use std::collections::{HashMap, hash_map::RandomState};
use std::hash::BuildHasher;
use std::io;
use std::net::SocketAddr;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use mio::{Interest, Registry, Token, net::UdpSocket};
use tracing::{debug, warn};

use crate::network::{
    MDNS_PORT, MioSocketHandler, create_ipv4_forwarding_socket, create_ipv6_forwarding_socket,
    multicast_destination,
};

use super::{RelayStatistics, dns};

const QUERY_TIMEOUT: Duration = Duration::from_secs(3);
const MAX_PENDING_PER_ROUTE: usize = 256;

struct PendingQuery {
    client: SocketAddr,
    original_id: [u8; 2],
    deadline: Instant,
}

struct Route {
    socket: UdpSocket,
    source: Token,
    destination: SocketAddr,
    pending: HashMap<u16, PendingQuery>,
    ids: RandomState,
}

#[derive(Default)]
pub(super) struct LegacyQueries {
    routes: HashMap<Token, Route>,
    routes_by_source: HashMap<Token, Vec<Token>>,
    buffer: Vec<u8>,
}

impl LegacyQueries {
    pub(super) fn new(
        registry: &Registry,
        handlers: &HashMap<Token, MioSocketHandler>,
        mut next_token: usize,
        buffer_size: usize,
    ) -> Result<Self> {
        let mut relay = Self { buffer: vec![0; buffer_size], ..Self::default() };
        for (&source, handler) in handlers {
            for dest in &handler.destination_sockets {
                let name = &dest.interface_name;
                let (destination, socket) = if handler.is_ipv6 {
                    (multicast_destination(true, name)?, create_ipv6_forwarding_socket(name))
                } else {
                    (multicast_destination(false, name)?, create_ipv4_forwarding_socket(name))
                };
                let mut socket = socket.with_context(|| format!("opening legacy mDNS socket on {name}"))?;
                let token = Token(next_token);
                next_token += 1;
                registry.register(&mut socket, token, Interest::READABLE)?;
                relay.routes.insert(token, Route {
                    socket, source, destination, pending: HashMap::new(), ids: RandomState::new(),
                });
                relay.routes_by_source.entry(source).or_default().push(token);
            }
        }
        Ok(relay)
    }

    pub(super) fn forward(
        &mut self, source: Token, client: SocketAddr, packet: &mut [u8], stats: &RelayStatistics,
    ) {
        if client.ip().is_unspecified() || client.ip().is_multicast() || client.port() == 0
            || !dns::has_question(packet)
        {
            return;
        }

        let Some(tokens) = self.routes_by_source.get(&source) else { return };
        let original_id = [packet[0], packet[1]];
        let now = Instant::now();
        for token in tokens {
            let route = self.routes.get_mut(token).expect("registered legacy route");
            route.pending.retain(|_, entry| entry.deadline > now);
            if route.pending.len() == MAX_PENDING_PER_ROUTE {
                stats.packets_dropped_error.fetch_add(1, Ordering::Relaxed);
                debug!(?source, "Legacy mDNS query queue is full");
                continue;
            }

            // IDs only need to be unique among queries on this socket.
            let mut id = route.ids.hash_one((client, original_id, now)) as u16;
            while route.pending.contains_key(&id) {
                id = id.wrapping_add(1);
            }
            packet[..2].copy_from_slice(&id.to_be_bytes());
            match route.socket.send_to(packet, route.destination) {
                Ok(_) => {
                    route.pending.insert(id, PendingQuery {
                        client, original_id, deadline: now + QUERY_TIMEOUT,
                    });
                    stats.packets_forwarded.fetch_add(1, Ordering::Relaxed);
                }
                Err(error) => {
                    stats.socket_errors.fetch_add(1, Ordering::Relaxed);
                    warn!(%error, "Failed to forward legacy mDNS query");
                }
            }
        }
        packet[..2].copy_from_slice(&original_id);
    }

    pub(super) fn receive(
        &mut self,
        token: Token,
        handlers: &HashMap<Token, MioSocketHandler>,
        stats: &RelayStatistics,
    ) {
        let Some(route) = self.routes.get_mut(&token) else { return };
        let listener = &handlers[&route.source].listening_socket;
        loop {
            let (length, responder) = match route.socket.recv_from(&mut self.buffer) {
                Ok(result) => result,
                Err(err) if err.kind() == io::ErrorKind::WouldBlock => break,
                Err(error) => {
                    stats.socket_errors.fetch_add(1, Ordering::Relaxed);
                    warn!(%error, "Failed to receive legacy mDNS response");
                    break;
                }
            };
            if responder.port() != MDNS_PORT {
                continue;
            }
            let packet = &mut self.buffer[..length];
            let Some(query) = dns::response_id(packet).and_then(|id| route.pending.get(&id)) else {
                continue;
            };
            if query.deadline <= Instant::now() {
                continue;
            }

            // More than one responder can answer the same question.
            packet[..2].copy_from_slice(&query.original_id);
            if let Err(error) = listener.send_to(packet, query.client) {
                stats.socket_errors.fetch_add(1, Ordering::Relaxed);
                warn!(%error, "Failed to return legacy mDNS response");
            } else {
                stats.packets_received.fetch_add(1, Ordering::Relaxed);
                stats.packets_forwarded.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}
