# 04-3. Clean-Room 核心算法参考实现（Swift 客户端 + Go 网关）

> 本文件提供 Clean-Room 开源复刻中最核心的 5 个算法与接口参考实现（Swift 6 macOS 客户端 + Go `pion/webrtc` 网关），全部基于公开标准规范编写，可直接作为工程骨架落地。

---

## 1. 通用双档视觉网格缩放器（Swift）

支持任意视觉编码器步长 `patch`（OpenAI / Qwen3.5 / Qwen4 均为 `32`，Qwen2.5-VL 可设为 `28`），实现：
- `scaleToBudget`：在 `maxTiles` 与单轴 `≤ 255` 约束下最大化等比分辨率并偶数对齐；
- `standardSize`：常规持续流 `≤ 768` tiles 封顶 + `< 0.41×ref` 下限抬升；
- `inspectSize`：按需高清视察帧 `0.78×ref` 目标 + `≤ 2,048` tiles 封顶（若不严格大于常规帧则跳过）。

```swift
import CoreGraphics
import Foundation

public enum TileBudgetScaler {
    /// 校验编码尺寸是否满足偶数、单轴 <= 255 网格、总网格 <= 4096 的硬约束
    public static func isValidFrameSize(width: Int, height: Int, patch: Int = 32, hardCap: Int = 4096) -> Bool {
        guard width >= 2, height >= 2, width % 2 == 0, height % 2 == 0 else { return false }
        let tx = (width + patch - 1) / patch
        let ty = (height + patch - 1) / patch
        return tx <= 255 && ty <= 255 && (tx * ty) <= hardCap
    }

    /// 枚举网格因子 (tx, ty)，求扣除缩略图条 padding 后的最大等比缩放偶数尺寸（不放大）
    public static func scaleToBudget(
        maxTiles: Int,
        patch: Int = 32,
        srcW: Double,
        srcH: Double,
        padW: Double = 0,
        padH: Double = 0
    ) -> CGSize {
        guard maxTiles >= 1, srcW >= 2, srcH >= 2 else { return .zero }
        var bestScale = 0.0
        let maxX = min(maxTiles, 255)
        for tx in 1...maxX {
            let ty = min(maxTiles / tx, 255)
            let sx = (Double(patch * tx) - padW) / srcW
            let sy = (Double(patch * ty) - padH) / srcH
            bestScale = max(bestScale, min(sx, sy))
        }
        let outW = 2.0 * min(floor(srcW * 0.5), (srcW * bestScale * 0.5).rounded(.awayFromZero))
        let outH = 2.0 * min(floor(srcH * 0.5), (srcH * bestScale * 0.5).rounded(.awayFromZero))
        return CGSize(width: max(2, outW), height: max(2, outH))
    }

    /// 常规持续流尺寸规划：超 768 缩回 768；<= 768 且低于 0.41×ref 时抬升（仍封顶 768）
    public static func standardSize(
        cur: CGSize,
        ref: CGSize,
        src: CGSize,
        pad: CGSize,
        patch: Int = 32,
        cruiseCap: Int = 768
    ) -> CGSize {
        let p = Double(patch)
        let curTiles = Int(ceil((cur.width + pad.width) / p)) * Int(ceil((cur.height + pad.height) / p))
        if curTiles > cruiseCap {
            return scaleToBudget(maxTiles: cruiseCap, patch: patch, srcW: src.width, srcH: src.height, padW: pad.width, padH: pad.height)
        }
        if cur.width >= ref.width * 0.41 && cur.height >= ref.height * 0.41 {
            return cur
        }
        let targetW = pad.width + 2.0 * min(floor(src.width * 0.5), (ref.width * 0.41 * 0.5).rounded(.awayFromZero))
        let targetH = pad.height + 2.0 * min(floor(src.height * 0.5), (ref.height * 0.41 * 0.5).rounded(.awayFromZero))
        let budget = min(Int(ceil(targetW / p)) * Int(ceil(targetH / p)), cruiseCap)
        let raised = scaleToBudget(maxTiles: budget, patch: patch, srcW: src.width, srcH: src.height, padW: pad.width, padH: pad.height)
        return (raised.width >= cur.width && raised.height >= cur.height) ? raised : cur
    }

    /// 按需 inspect 高清帧尺寸规划：0.78×ref 目标封顶 2,048 tiles；不大于常规帧返回 nil
    public static func inspectSize(
        std: CGSize,
        ref: CGSize,
        src: CGSize,
        strip: Double,
        portrait: Bool,
        patch: Int = 32,
        inspectCap: Int = 2048
    ) -> (activeSize: CGSize, inspectStrip: Double)? {
        guard std.width > 0, std.height > 0 else { return nil }
        let p = Double(patch)
        let fullW = std.width + (portrait ? 0 : strip)
        let fullH = std.height + (portrait ? strip : 0)
        let fullRefW = ref.width * (fullW / std.width)
        let fullRefH = ref.height * (fullH / std.height)
        let fullSrcW = src.width * (fullW / std.width)
        let fullSrcH = src.height * (fullH / std.height)

        let targetW = 2.0 * min(floor(fullSrcW * 0.5), (fullRefW * 0.78 * 0.5).rounded(.awayFromZero))
        let targetH = 2.0 * min(floor(fullSrcH * 0.5), (fullRefH * 0.78 * 0.5).rounded(.awayFromZero))
        let budget = min(Int(ceil(targetW / p)) * Int(ceil(targetH / p)), inspectCap)
        let full = scaleToBudget(maxTiles: budget, patch: patch, srcW: fullSrcW, srcH: fullSrcH)

        let ratio = portrait ? (full.height / fullH) : (full.width / fullW)
        let inspectStrip = strip > 0 ? 2.0 * (strip * ratio * 0.5).rounded(.awayFromZero) : 0
        let active = CGSize(
            width: max(0, full.width - (portrait ? 0 : inspectStrip)),
            height: max(0, full.height - (portrait ? inspectStrip : 0))
        )
        return (active.width > std.width && active.height > std.height) ? (active, inspectStrip) : nil
    }
}
```

---

## 2. 双独立 H.264 Annex-B SEI 编码器（Swift）

严格生成两条独立的 Annex-B SEI NALU（含 RBSP `00 00 03` 防竞争转义与 `0x80` 尾字节），在子类化 `LKRTCVideoEncoderH264` 的编码完成回调中前插至输出帧缓冲头部：

```swift
import Foundation

public enum AnnexBSEI {
    // Clean-Room 自定义 16 字节 UUID（实际工程中请用 uuidgen 生成自有专属 UUID）
    public static let customTimeUUID = Data([
        0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x47, 0x77,
        0x88, 0x99, 0x54, 0x49, 0x4D, 0x45, 0x00, 0x01
    ])
    public static let customViewUUID = Data([
        0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x47, 0x77,
        0x88, 0x99, 0x56, 0x49, 0x45, 0x57, 0x00, 0x01
    ])

    /// 封装单条 Annex-B SEI NALU（00 00 00 01 06 + RBSP 防竞争转义 + 0x80）
    public static func wrapNALU(_ rbsp: Data) -> Data {
        var out = Data([0x00, 0x00, 0x00, 0x01, 0x06])
        out.reserveCapacity(rbsp.count + 16)
        var zeroRun = 0
        for byte in rbsp {
            if zeroRun == 2 && byte <= 0x03 {
                out.append(0x03)
                zeroRun = 0
            }
            out.append(byte)
            zeroRun = (byte == 0) ? (zeroRun + 1) : 0
        }
        out.append(0x80)
        return out
    }

    /// 输出两条独立 Annex-B SEI NALU：NALU #1 时序快照 + NALU #2 视口与光标快照
    public static func encodeDualSEI(
        ntp64: UInt64,
        submitMonoUs: UInt64,
        displayMonoUs: Int64?,
        activeDisplay1Based: UInt8?,
        cursorDisplay1Based: UInt8?,
        cursorX: Int32?,
        cursorY: Int32?
    ) -> Data {
        var timePayload = Data([0x05, 0x28]) + customTimeUUID
        timePayload.appendBigEndian(ntp64)
        timePayload.appendBigEndian(submitMonoUs)
        timePayload.appendBigEndian(UInt64(bitPattern: displayMonoUs ?? Int64.min))

        var out = wrapNALU(timePayload)
        if let viewIdx = activeDisplay1Based, viewIdx >= 1 {
            var viewPayload = Data([0x05, 0x1A]) + customViewUUID
            viewPayload.append(viewIdx)
            if let curIdx = cursorDisplay1Based, curIdx >= 1, let x = cursorX, let y = cursorY {
                viewPayload.append(curIdx)
                viewPayload.appendBigEndian(UInt32(bitPattern: x))
                viewPayload.appendBigEndian(UInt32(bitPattern: y))
            } else {
                viewPayload.append(Data(count: 9))
            }
            out.append(wrapNALU(viewPayload))
        }
        return out
    }
}

private extension Data {
    mutating func appendBigEndian<T: FixedWidthInteger>(_ value: T) {
        var be = value.bigEndian
        Swift.withUnsafeBytes(of: &be) { append(contentsOf: $0) }
    }
}
```

---

## 3. 流式动作执行与物理打断协调器（Swift）

实现单活 `LiveTyping`、`delta` 实时预览、`stale_context` 新鲜度拦截与选择性释放模型按键：

```swift
public actor ActionExecutor {
    private var interruptionRev: UInt64 = 0
    private var lastInterruptNTPMs: Int64 = 0
    private var activeTypingID: String?
    private var pendingReviewID: String?

    /// 全局 CGEventTap 收到非 AGENT_MAGIC 物理事件时调用：
    /// 毫秒级中止流式打字与确认窗，仅释放模型按住的键鼠，立即返回 NACK
    public func onPhysicalInput(scope: String, monoSec: Double, nowNTPMs: Int64) async -> NackMessage {
        interruptionRev &+= 1
        lastInterruptNTPMs = nowNTPMs
        activeTypingID = nil
        if let revID = pendingReviewID {
            pendingReviewID = nil
            await overlays.cancelConfirmation(revID)
        }
        let heldMods = await desktopInput.releaseModelHeldOnly(scope: scope)
        return NackMessage(
            nack: "NACK user-input scope=\(scope) since=\(monoSec) latest=\(monoSec)",
            heldModifiers: heldMods
        )
    }

    public func apply(_ u: CommandUpdate) async -> CommandResult? {
        if let capNTP = u.inputVideoCaptureNTPMs, capNTP < lastInterruptNTPMs {
            return .skipped(u.commandID, code: "stale_context")
        }
        switch u.op {
        case .begin where u.commandType == "text":
            guard activeTypingID == nil else {
                return .error(u.commandID, message: "Overlapping LiveTyping session")
            }
            activeTypingID = u.commandID
            return nil
        case .delta where u.commandID == activeTypingID:
            if let chunk = u.append {
                await desktopInput.typeUTF8(chunk, interKeyDelayMs: 0.25)
            }
            return nil
        case .delta:
            // 流式 label 预览或光栅 ink 路径点增量追加
            await overlays.applyStreamingDelta(u)
            return nil
        case .cancelled:
            if activeTypingID == u.commandID { activeTypingID = nil }
            await overlays.cancel(u.commandID)
            return nil
        case .ready:
            if activeTypingID == u.commandID {
                activeTypingID = nil
                return .succeeded(u.commandID, timestampSec: monotonicSeconds())
            }
            return await executeStructuredCommand(u.command!)
        default:
            return nil
        }
    }
}
```

---

## 4. 网关全 AU 多 SEI 解析器与统一模型适配接口（Go）

```go
package gateway

import (
	"context"
	"encoding/binary"
	"time"
)

type TimeSEI struct {
	NTP64         uint64
	SubmitMonoUs  uint64
	DisplayMonoUs *int64 // nil 表示收到 Int64.min 哨兵值
}

type ViewSEI struct {
	ViewDisplay   uint8 // 1-based 活动屏索引
	CursorDisplay uint8 // 0 表示未命中或越界
	CursorX       int32
	CursorY       int32
}

type FrameEnvelope struc