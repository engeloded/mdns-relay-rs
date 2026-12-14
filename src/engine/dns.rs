const HEADER_LEN: usize = 12;
const RESPONSE_BIT: u8 = 0x80;
const OPCODE_MASK: u8 = 0x78;

pub(super) fn is_query(packet: &[u8]) -> bool {
    packet.len() >= HEADER_LEN && packet[2] & (RESPONSE_BIT | OPCODE_MASK) == 0
}

pub(super) fn response_id(packet: &[u8]) -> Option<u16> {
    (packet.len() >= HEADER_LEN && packet[2] & (RESPONSE_BIT | OPCODE_MASK) == RESPONSE_BIT)
        .then(|| u16::from_be_bytes([packet[0], packet[1]]))
}

pub(super) fn has_question(packet: &[u8]) -> bool {
    is_query(packet) && packet[4..6] != [0, 0] && question_classes(packet, |_| {})
}

pub(super) fn request_multicast_replies(packet: &mut [u8]) {
    if !is_query(packet) {
        return;
    }
    let mut unicast_questions = Vec::new();
    if question_classes(packet, |offset| {
        if packet[offset] & 0x80 != 0 {
            unicast_questions.push(offset);
        }
    }) {
        for offset in unicast_questions {
            packet[offset] &= 0x7f;
        }
    }
}

fn question_classes(packet: &[u8], mut visit: impl FnMut(usize)) -> bool {
    let count = u16::from_be_bytes([packet[4], packet[5]]);
    let mut offset = HEADER_LEN;
    for _ in 0..count {
        loop {
            match packet.get(offset).copied() {
                Some(0) => {
                    offset += 1;
                    break;
                }
                Some(1..=63) => offset += 1 + usize::from(packet[offset]),
                Some(0xc0..=0xff) if offset + 1 < packet.len() => {
                    offset += 2;
                    break;
                }
                _ => return false,
            }
        }
        // QTYPE and QCLASS are both two bytes.
        if offset + 4 > packet.len() {
            return false;
        }
        visit(offset + 2);
        offset += 4;
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clears_unicast_bit_in_each_question_only() {
        let mut query = [
            0, 0, 0, 0, 0, 2, 0, 1, 0, 0, 0, 0,
            1, b'a', 0, 0, 1, 0x80, 1,
            0xc0, 12, 0, 28, 0x80, 1,
            0xc0, 12, 0, 1, 0x80, 1,
        ];
        assert!(has_question(&query));
        request_multicast_replies(&mut query);
        assert_eq!(query[17], 0);
        assert_eq!(query[23], 0);
        assert_eq!(query[29], 0x80);
    }

    #[test]
    fn leaves_truncated_and_response_packets_unchanged() {
        let truncated = [0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0x80, 1, 0xc0];
        let mut packet = truncated;
        assert!(!has_question(&packet));
        request_multicast_replies(&mut packet);
        assert_eq!(packet, truncated);

        packet[2] = 0x84;
        let response = packet;
        request_multicast_replies(&mut packet);
        assert_eq!(packet, response);
        assert_eq!(response_id(&packet), Some(0));
    }
}
