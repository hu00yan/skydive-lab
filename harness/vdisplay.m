// vdisplay: create, list, and hold private CGVirtualDisplay heads on macOS 13+.
// Built and driven by harness/vdisplay.py. One JSON line per event on stdout.
//
//   vdisplay list
//   vdisplay hold --width 1440 --height 900 --scale 2 --name Skydive --seconds 30
//
// `hold` creates one virtual display, applies a HiDPI mode, prints
// {"event":"created","display_id":N,...} and stays alive until --seconds
// elapse or the process is terminated. The display is torn down when the
// process exits (the window server drops it with its owner). Exit codes:
// 0 ok, 2 usage, 3 class missing, 4 create failed, 5 apply failed.

#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/message.h>
#import <objc/runtime.h>
#import <signal.h>
#import <unistd.h>

static void emit(NSDictionary *obj) {
    NSData *d = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
    if (!d) return;
    fwrite(d.bytes, 1, d.length, stdout);
    fputc('\n', stdout);
    fflush(stdout);
}

static void emitList(void) {
    uint32_t n = 0;
    CGDirectDisplayID ids[32];
    CGGetOnlineDisplayList(32, ids, &n);
    NSMutableArray *out = [NSMutableArray array];
    for (uint32_t i = 0; i < n; i++) {
        CGDirectDisplayID did = ids[i];
        CGRect b = CGDisplayBounds(did);
        CGDisplayModeRef mode = CGDisplayCopyDisplayMode(did);
        size_t pw = mode ? CGDisplayModeGetPixelWidth(mode) : 0;
        size_t ph = mode ? CGDisplayModeGetPixelHeight(mode) : 0;
        size_t w = mode ? CGDisplayModeGetWidth(mode) : 0;
        size_t h = mode ? CGDisplayModeGetHeight(mode) : 0;
        if (mode) CFRelease(mode);
        NSMutableDictionary *e = [@{
            @"id": @(did),
            @"online": @YES,
            @"main": @(CGDisplayIsMain(did) ? YES : NO),
            @"active": @(CGDisplayIsActive(did) ? YES : NO),
            @"asleep": @(CGDisplayIsAsleep(did) ? YES : NO),
            @"bounds_x": @(b.origin.x), @"bounds_y": @(b.origin.y),
            @"bounds_w": @(b.size.width), @"bounds_h": @(b.size.height),
            @"mode_w": @(w), @"mode_h": @(h), @"pixel_w": @(pw), @"pixel_h": @(ph),
            @"vendor": @(CGDisplayVendorNumber(did)),
            @"product": @(CGDisplayModelNumber(did)),
        } mutableCopy];
        for (NSScreen *s in [NSScreen screens]) {
            NSNumber *num = s.deviceDescription[@"NSScreenNumber"];
            if (num && [num unsignedIntValue] == did) {
                e[@"name"] = s.localizedName ?: @"";
                e[@"ns_scale"] = @(s.backingScaleFactor);
                e[@"ns_frame"] = @[@(s.frame.origin.x), @(s.frame.origin.y),
                                   @(s.frame.size.width), @(s.frame.size.height)];
            }
        }
        if (!e[@"name"]) e[@"name"] = @"";
        [out addObject:e];
    }
    emit(@{@"event": @"list", @"count": @(n), @"displays": out});
}

static volatile sig_atomic_t g_stop = 0;
static void onSignal(int sig) { (void)sig; g_stop = 1; }

static int holdDisplay(NSDictionary *opts) {
    Class descCls = objc_getClass("CGVirtualDisplayDescriptor");
    Class modeCls = objc_getClass("CGVirtualDisplayMode");
    Class setCls = objc_getClass("CGVirtualDisplaySettings");
    Class dispCls = objc_getClass("CGVirtualDisplay");
    if (!descCls || !modeCls || !setCls || !dispCls) {
        emit(@{@"event": @"error", @"message": @"CGVirtualDisplay classes unavailable"});
        return 3;
    }
    NSUInteger width = [opts[@"width"] unsignedIntegerValue];
    NSUInteger height = [opts[@"height"] unsignedIntegerValue];
    double refresh = [opts[@"refresh"] doubleValue];
    BOOL hidpi = [opts[@"hidpi"] boolValue];
    NSString *name = opts[@"name"];

    id desc = ((id (*)(id, SEL))objc_msgSend)((id)descCls, sel_registerName("alloc"));
    desc = ((id (*)(id, SEL))objc_msgSend)(desc, sel_registerName("init"));
    ((void (*)(id, SEL, NSString *))objc_msgSend)(desc, sel_registerName("setName:"), name);
    ((void (*)(id, SEL, uint32_t))objc_msgSend)(desc, sel_registerName("setVendorID:"), 0x534B);
    ((void (*)(id, SEL, uint32_t))objc_msgSend)(desc, sel_registerName("setProductID:"), 0x5644);
    ((void (*)(id, SEL, uint32_t))objc_msgSend)(desc, sel_registerName("setSerialNum:"), 0x0001);
    ((void (*)(id, SEL, uint32_t))objc_msgSend)(desc, sel_registerName("setMaxPixelsWide:"), (uint32_t)width);
    ((void (*)(id, SEL, uint32_t))objc_msgSend)(desc, sel_registerName("setMaxPixelsHigh:"), (uint32_t)height);
    double mmW = (double)width / 96.0 * 25.4, mmH = (double)height / 96.0 * 25.4;
    ((void (*)(id, SEL, CGSize))objc_msgSend)(desc, sel_registerName("setSizeInMillimeters:"),
                                              CGSizeMake(mmW, mmH));
    ((void (*)(id, SEL, CGPoint))objc_msgSend)(desc, sel_registerName("setRedPrimary:"),
                                               CGPointMake(0.68, 0.32));
    ((void (*)(id, SEL, CGPoint))objc_msgSend)(desc, sel_registerName("setGreenPrimary:"),
                                               CGPointMake(0.265, 0.69));
    ((void (*)(id, SEL, CGPoint))objc_msgSend)(desc, sel_registerName("setBluePrimary:"),
                                               CGPointMake(0.15, 0.06));
    ((void (*)(id, SEL, CGPoint))objc_msgSend)(desc, sel_registerName("setWhitePoint:"),
                                               CGPointMake(0.3127, 0.3290));
    dispatch_queue_t q = dispatch_queue_create("skydive.vdisplay", NULL);
    ((void (*)(id, SEL, dispatch_queue_t))objc_msgSend)(desc, sel_registerName("setQueue:"), q);
    ((void (*)(id, SEL, id))objc_msgSend)(desc, sel_registerName("setTerminationHandler:"), nil);

    id display = ((id (*)(id, SEL))objc_msgSend)((id)dispCls, sel_registerName("alloc"));
    display = ((id (*)(id, SEL, id))objc_msgSend)(
        display, sel_registerName("initWithDescriptor:"), desc);
    if (!display) {
        emit(@{@"event": @"error", @"message": @"initWithDescriptor returned nil"});
        return 4;
    }
    id settings = ((id (*)(id, SEL))objc_msgSend)(
        ((id (*)(id, SEL))objc_msgSend)((id)setCls, sel_registerName("alloc")),
        sel_registerName("init"));
    ((void (*)(id, SEL, BOOL))objc_msgSend)(settings, sel_registerName("setHiDPI:"), hidpi ? YES : NO);
    id mode = ((id (*)(id, SEL, NSUInteger, NSUInteger, double))objc_msgSend)(
        ((id (*)(id, SEL))objc_msgSend)((id)modeCls, sel_registerName("alloc")),
        sel_registerName("initWithWidth:height:refreshRate:"), width, height, refresh);
    ((void (*)(id, SEL, NSArray *))objc_msgSend)(settings, sel_registerName("setModes:"), @[mode]);
    BOOL rc = ((BOOL (*)(id, SEL, id))objc_msgSend)(display, sel_registerName("applySettings:"), settings);
    uint32_t did = ((uint32_t (*)(id, SEL))objc_msgSend)(display, sel_registerName("displayID"));
    emit(@{@"event": @"created", @"display_id": @(did), @"apply_rc": @(rc ? 1 : 0),
           @"applied": @(rc ? YES : NO),
           @"width": @(width), @"height": @(height), @"hidpi": @(hidpi ? YES : NO),
           @"refresh": @(refresh), @"name": name});
    if (!rc) return 5;

    signal(SIGINT, onSignal);
    signal(SIGTERM, onSignal);
    double seconds = [opts[@"seconds"] doubleValue];
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:seconds];
    BOOL announced = NO;
    while (!g_stop) {
        if (!announced) {
            uint32_t n = 0;
            CGDirectDisplayID ids[32];
            CGGetOnlineDisplayList(32, ids, &n);
            BOOL seen = NO;
            for (uint32_t i = 0; i < n; i++) if (ids[i] == did) seen = YES;
            if (seen) {
                emit(@{@"event": @"online", @"display_id": @(did), @"online_count": @(n)});
                announced = YES;
            }
        }
        if ([deadline timeIntervalSinceNow] <= 0) break;
        usleep(100000);
    }
    // Release: dropping the last reference tears the display down.
    display = nil; desc = nil; settings = nil; mode = nil;
    emit(@{@"event": @"released", @"display_id": @(did)});
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc < 2) {
            fprintf(stderr, "usage: vdisplay list | hold [...]\n");
            return 2;
        }
        NSString *cmd = [NSString stringWithUTF8String:argv[1]];
        if ([cmd isEqualToString:@"list"]) {
            emitList();
            return 0;
        }
        if ([cmd isEqualToString:@"hold"]) {
            NSMutableDictionary *opts = [@{
                @"width": @1440, @"height": @900, @"refresh": @60.0,
                @"hidpi": @YES, @"name": @"Skydive-VD", @"seconds": @15.0,
            } mutableCopy];
            for (int i = 2; i < argc; i++) {
                NSString *a = [NSString stringWithUTF8String:argv[i]];
                if ([a isEqualToString:@"--width"] && i + 1 < argc) opts[@"width"] = @(atoi(argv[++i]));
                else if ([a isEqualToString:@"--height"] && i + 1 < argc) opts[@"height"] = @(atoi(argv[++i]));
                else if ([a isEqualToString:@"--refresh"] && i + 1 < argc) opts[@"refresh"] = @(atof(argv[++i]));
                else if ([a isEqualToString:@"--seconds"] && i + 1 < argc) opts[@"seconds"] = @(atof(argv[++i]));
                else if ([a isEqualToString:@"--name"] && i + 1 < argc) opts[@"name"] = [NSString stringWithUTF8String:argv[++i]];
                else if ([a isEqualToString:@"--hidpi"] && i + 1 < argc) opts[@"hidpi"] = @(atoi(argv[++i]) != 0);
            }
            return holdDisplay(opts);
        }
        fprintf(stderr, "unknown command %s\n", argv[1]);
        return 2;
    }
}
