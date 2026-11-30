package com.centripump.phm

import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * 局域网 UDP 8766 HMAC-SHA256 自动发现与私网网段识别客户端（严格对齐 src/frontend/lan.py）。
 */
object LanDiscoveryClient {
    private const val DISCOVERY_PORT = 8766
    private const val TIMEOUT_MS = 900
    private val VIRTUAL_IFACE_KEYWORDS = listOf("tun", "tap", "ppp", "dummy", "rmnet", "ccmni", "veth", "docker")

    private fun isPrivateRfc1918(addr: Inet4Address): Boolean {
        val bytes = addr.address
        val first = bytes[0].toInt() and 0xFF
        val second = bytes[1].toInt() and 0xFF
        if (addr.isLoopbackAddress || addr.isLinkLocalAddress || addr.isMulticastAddress) return false
        return first == 192 && second == 168 ||
            first == 10 ||
            (first == 172 && second in 16..31)
    }

    private fun interfaceScore(name: String, ip: Inet4Address): Int {
        val lower = name.lowercase()
        val wlanBonus = if (lower.startsWith("wlan") || lower.startsWith("eth")) 0 else 5
        val b0 = ip.address[0].toInt() and 0xFF
        val b1 = ip.address[1].toInt() and 0xFF
        val rangeScore = when {
            b0 == 192 && b1 == 168 -> 0
            b0 == 10 -> 1
            else -> 2
        }
        return wlanBonus + rangeScore
    }

    /** 读取本机当前活跃私网 IPv4 的前 3 段（如 "192.168.90"），用于网段兜底扫描优先级排序。 */
    fun detectLocalSubnetPrefix(): String {
        val candidates = mutableListOf<Pair<Int, String>>()
        runCatching {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return ""
            while (interfaces.hasMoreElements()) {
                val nif = interfaces.nextElement()
                if (!nif.isUp || nif.isLoopback) continue
                val nameLower = nif.name.lowercase()
                if (VIRTUAL_IFACE_KEYWORDS.any { nameLower.contains(it) }) continue
                for (ifAddr in nif.interfaceAddresses) {
                    val addr = ifAddr.address
                    if (addr is Inet4Address && isPrivateRfc1918(addr)) {
                        val host = addr.hostAddress ?: continue
                        val parts = host.split('.')
                        if (parts.size == 4) {
                            candidates += interfaceScore(nif.name, addr) to "${parts[0]}.${parts[1]}.${parts[2]}"
                        }
                    }
                }
            }
        }
        return candidates.minByOrNull { it.first }?.second.orEmpty()
    }

    private fun collectBroadcastTargets(): List<InetAddress> {
        val targets = linkedSetOf<InetAddress>()
        runCatching {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces != null && interfaces.hasMoreElements()) {
                val nif = interfaces.nextElement()
                if (!nif.isUp || nif.isLoopback) continue
                val nameLower = nif.name.lowercase()
                if (VIRTUAL_IFACE_KEYWORDS.any { nameLower.contains(it) }) continue
                for (ifAddr in nif.interfaceAddresses) {
                    val addr = ifAddr.address
                    val bcast = ifAddr.broadcast
                    if (addr is Inet4Address && isPrivateRfc1918(addr) && bcast != null) {
                        targets.add(bcast)
                    }
                }
            }
        }
        runCatching { targets.add(InetAddress.getByName("255.255.255.255")) }
        runCatching { targets.add(InetAddress.getByName("10.0.2.2")) }
        return targets.toList()
    }

    private fun hmacSha256Hex(secretKey: String, payload: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(secretKey.toByteArray(StandardCharsets.UTF_8), "HmacSHA256"))
        val digest = mac.doFinal(payload.toByteArray(StandardCharsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    private fun constantTimeEquals(a: String, b: String): Boolean {
        return MessageDigest.isEqual(
            a.toByteArray(StandardCharsets.UTF_8),
            b.toByteArray(StandardCharsets.UTF_8),
        )
    }

    /** 使用访问密钥发送带 HMAC 签名的 UDP 广播，校验回包后返回局域网服务端 URL。 */
    fun discover(secretKey: String): String {
        val trimmed = secretKey.trim()
        if (trimmed.isEmpty()) return ""
        val ts = System.currentTimeMillis() / 1000L
        val probeMac = hmacSha256Hex(trimmed, "discover:centripump-phm:$ts")
        val probeBytes = JSONObject()
            .put("probe", "centripump-phm")
            .put("ts", ts)
            .put("mac", probeMac)
            .toString()
            .toByteArray(StandardCharsets.UTF_8)

        return runCatching {
            DatagramSocket().use { socket ->
                socket.broadcast = true
                socket.soTimeout = TIMEOUT_MS
                for (target in collectBroadcastTargets()) {
                    runCatching {
                        socket.send(DatagramPacket(probeBytes, probeBytes.size, target, DISCOVERY_PORT))
                    }
                }
                val deadline = System.currentTimeMillis() + TIMEOUT_MS
                val buf = ByteArray(2048)
                while (System.currentTimeMillis() < deadline) {
                    val remaining = (deadline - System.currentTimeMillis()).toInt().coerceAtLeast(50)
                    socket.soTimeout = remaining
                    val packet = DatagramPacket(buf, buf.size)
                    socket.receive(packet)
                    val text = String(packet.data, 0, packet.length, StandardCharsets.UTF_8)
                    val reply = JSONObject(text)
                    if (reply.optString("service") != "centripump-phm") continue
                    val url = reply.optString("url")
                    val version = reply.optString("version")
                    val replyTs = reply.optLong("ts", -1L)
                    val replyMac = reply.optString("mac")
                    if (url.isEmpty() || version.isEmpty() || replyTs <= 0L || replyMac.isEmpty()) continue
                    val expectedMac = hmacSha256Hex(trimmed, "reply:centripump-phm:$url:$version:$replyTs")
                    if (constantTimeEquals(replyMac, expectedMac)) {
                        return@use url
                    }
                }
                ""
            }
        }.getOrDefault("")
    }
}
