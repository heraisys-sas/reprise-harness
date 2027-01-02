// metaai_reprise.m — dylib d'injection pour la copie patchée "Meta AI Reprise.app"
//
// Voie QuickEntry transposée à Meta AI (native SwiftUI, pas d'Electron) :
// insertion dans le composer par API in-process (aucune Accessibilité, aucun CDP).
// Chargée via DYLD_INSERT_LIBRARIES dans la copie ré-signée ad-hoc (sans
// hardened runtime). L'original /Applications/Meta AI.app n'est jamais modifié.
//
// Socket : ~/.reprise/run/metaai-reprise-trigger.sock (0600, dossier 0700, #323),
// chemin fourni à la compilation par metaai_reprise_build (runtime_paths), requêtes JSON newline :
//   {"cmd":"dump"}                       → arbre des fenêtres/vues dans le log
//   {"cmd":"insert","text":"..."}        → écrit le texte dans le NSTextView du composer
//   {"cmd":"attach","paths":["/..."]}    → joint des images PNG/JPEG/WebP via NSDraggingInfo (pasteboard privé)
// Réponse JSON sur la même connexion, puis fermeture.

#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#import <fcntl.h>
#import <libproc.h>
#import <sys/socket.h>
#import <sys/stat.h>
#import <sys/un.h>
#import <pwd.h>
#import <signal.h>
#import <unistd.h>

static NSString *LogPath(void) {
    return [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Logs/reprise/metaai-reprise-dylib.log"];
}

#ifndef REPRISE_METAAI_SOCKET_REL
#define REPRISE_METAAI_SOCKET_REL @".reprise/run/metaai-reprise-trigger.sock"  // miroir de runtime_paths
#endif

static NSString *SockPath(void) {
    return [NSHomeDirectory() stringByAppendingPathComponent:REPRISE_METAAI_SOCKET_REL];
}

// Dossier d'exécution Reprise (#323) : créé en 0700 s'il manque, puis refusé
// s'il est un lien, n'appartient pas à l'utilisateur ou s'ouvre au groupe/autres.
static BOOL ensureRunDir(NSString *dir) {
    mkdir([dir stringByDeletingLastPathComponent].fileSystemRepresentation, 0700);
    if (mkdir(dir.fileSystemRepresentation, 0700) != 0 && errno != EEXIST) return NO;
    struct stat st;
    if (lstat(dir.fileSystemRepresentation, &st) != 0) return NO;
    if (S_ISLNK(st.st_mode) || !S_ISDIR(st.st_mode)) return NO;
    if (st.st_uid != getuid() || (st.st_mode & 0077) != 0) return NO;
    return YES;
}

// Ne démarrer le listener que dans le process principal de l'app
// (les helpers WebKit/XPC héritent de la dylib via Sparkle et tenteraient
// de re-binder la socket). Le binaire principal finit par /MacOS/Meta AI.
static BOOL isMainAppProcess(void) {
    char path[PROC_PIDPATHINFO_MAXSIZE];
    if (proc_pidpath(getpid(), path, sizeof(path)) <= 0) return NO;
    NSString *exe = [NSString stringWithUTF8String:path];
    return [exe hasSuffix:@"/Contents/MacOS/Meta AI"];
}

static void mlog(NSString *fmt, ...) NS_FORMAT_FUNCTION(1, 2);
static void mlog(NSString *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    NSString *line = [[NSString alloc] initWithFormat:fmt arguments:args];
    va_end(args);
    NSString *stamped = [NSString stringWithFormat:@"[%@] %@\n",
        [NSDateFormatter localizedStringFromDate:[NSDate date]
                                       dateStyle:NSDateFormatterShortStyle
                                       timeStyle:NSDateFormatterMediumStyle], line];
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *dir = [LogPath() stringByDeletingLastPathComponent];
    if (![fm fileExistsAtPath:dir]) [fm createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    FILE *f = fopen(LogPath().fileSystemRepresentation, "a");
    if (f) { fputs(stamped.UTF8String, f); fclose(f); }
}

// Collecte récursive des vues d'un type donné (ASTextView, boutons…)
static void collectViews(NSView *view, Class klass, NSMutableArray *out) {
    if (!view) return;
    if ([view isKindOfClass:klass]) [out addObject:view];
    for (NSView *child in view.subviews) collectViews(child, klass, out);
}

static void collectDropViews(NSView *view, NSMutableArray *out) {
    if (!view) return;
    NSString *cls = NSStringFromClass([view class]);
    if ([cls containsString:@"DraggingDestinationView"] &&
        [view respondsToSelector:@selector(performDragOperation:)]) {
        [out addObject:view];
    }
    for (NSView *child in view.subviews) collectDropViews(child, out);
}

static NSString *jsonReply(NSDictionary *dict) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:dict options:0 error:nil];
    if (!data) return @"{\"ok\":false,\"note\":\"erreur json\"}";
    return [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
}

static const off_t kMaxAttachBytes = 10 * 1024 * 1024;

static BOOL isSupportedImageFile(NSString *path, NSString **reasonOut) {
    if (![path isKindOfClass:[NSString class]] || path.length == 0 || path.length > 4096) {
        if (reasonOut) *reasonOut = @"chemin d'image vide ou invalide";
        return NO;
    }
    if (![path hasPrefix:@"/"] ||
        [path.pathComponents containsObject:@".."] ||
        [path rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location != NSNotFound) {
        if (reasonOut) *reasonOut = @"chemin d'image absolu normalisé requis";
        return NO;
    }
    NSString *ext = path.pathExtension.lowercaseString;
    if (![@[@"png", @"jpg", @"jpeg", @"webp"] containsObject:ext]) {
        if (reasonOut) *reasonOut = @"extension image non supportée (png/jpg/jpeg/webp)";
        return NO;
    }
    struct stat st;
    if (lstat(path.fileSystemRepresentation, &st) != 0) {
        if (reasonOut) *reasonOut = @"image introuvable";
        return NO;
    }
    if (S_ISLNK(st.st_mode) || !S_ISREG(st.st_mode)) {
        if (reasonOut) *reasonOut = @"lien symbolique ou fichier non régulier refusé";
        return NO;
    }
    if (st.st_size <= 0 || st.st_size > kMaxAttachBytes) {
        if (reasonOut) *reasonOut = @"taille d'image hors limite (1..10 Mio)";
        return NO;
    }
    int fd = open(path.fileSystemRepresentation, O_RDONLY | O_NOFOLLOW);
    if (fd < 0) {
        if (reasonOut) *reasonOut = @"impossible d'ouvrir l'image";
        return NO;
    }
    unsigned char hdr[16];
    ssize_t n = read(fd, hdr, sizeof(hdr));
    close(fd);
    BOOL magicOk = NO;
    if ([ext isEqualToString:@"png"]) {
        static const unsigned char kPngSig[8] = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A};
        magicOk = (n >= 16 && memcmp(hdr, kPngSig, 8) == 0 && memcmp(hdr + 12, "IHDR", 4) == 0);
    } else if ([ext isEqualToString:@"jpg"] || [ext isEqualToString:@"jpeg"]) {
        magicOk = (n >= 3 && hdr[0] == 0xFF && hdr[1] == 0xD8 && hdr[2] == 0xFF);
    } else if ([ext isEqualToString:@"webp"]) {
        magicOk = (n >= 12 && memcmp(hdr, "RIFF", 4) == 0 && memcmp(hdr + 8, "WEBP", 4) == 0);
    }
    if (!magicOk) {
        if (reasonOut) *reasonOut = @"signature binaire d'image invalide";
        return NO;
    }
    return YES;
}

@interface RepriseDraggingInfo : NSObject <NSDraggingInfo>
@property (nonatomic, strong) NSWindow *targetWindow;
@property (nonatomic) NSPoint dragPoint;
@property (nonatomic, strong) NSPasteboard *board;
@property (nonatomic) NSInteger sequence;
@property (nonatomic, copy) NSArray<NSURL *> *fileURLs;
@end

@implementation RepriseDraggingInfo
@synthesize draggingFormation = _draggingFormation;
@synthesize animatesToDestination = _animatesToDestination;
@synthesize numberOfValidItemsForDrop = _numberOfValidItemsForDrop;
@synthesize springLoadingHighlight = _springLoadingHighlight;

- (NSWindow *)draggingDestinationWindow { return self.targetWindow; }
- (NSDragOperation)draggingSourceOperationMask { return NSDragOperationCopy; }
- (NSPoint)draggingLocation { return self.dragPoint; }
- (NSPoint)draggedImageLocation { return self.dragPoint; }
- (NSImage *)draggedImage { return nil; }
- (NSPasteboard *)draggingPasteboard { return self.board; }
- (id)draggingSource { return nil; }
- (NSInteger)draggingSequenceNumber { return self.sequence; }
- (void)slideDraggedImageTo:(NSPoint)screenPoint { (void)screenPoint; }
- (NSArray<NSString *> *)namesOfPromisedFilesDroppedAtDestination:(NSURL *)dropDestination {
    (void)dropDestination;
    return nil;
}
- (void)resetSpringLoading {}
- (void)enumerateDraggingItemsWithOptions:(NSDraggingItemEnumerationOptions)enumOpts
                                  forView:(NSView *)view
                                  classes:(NSArray<Class> *)classArray
                            searchOptions:(NSDictionary<NSPasteboardReadingOptionKey, id> *)searchOptions
                               usingBlock:(void (^)(NSDraggingItem *, NSInteger, BOOL *))block {
    (void)enumOpts; (void)view; (void)searchOptions;
    if (!block) return;
    BOOL wantsURL = NO;
    for (Class c in classArray) {
        if (c == [NSURL class] || [NSURL isSubclassOfClass:c]) { wantsURL = YES; break; }
    }
    if (!wantsURL && classArray.count > 0) return;
    NSInteger idx = 0;
    for (NSURL *url in self.fileURLs) {
        BOOL stop = NO;
        NSDraggingItem *item = [[NSDraggingItem alloc] initWithPasteboardWriter:url];
        [item setDraggingFrame:NSMakeRect(self.dragPoint.x, self.dragPoint.y, 1, 1) contents:nil];
        block(item, idx++, &stop);
        if (stop) break;
    }
}
@end

static NSString *expandPath(NSString *p) {
    if (![p hasPrefix:@"~"]) return p;
    return [NSHomeDirectory() stringByAppendingPathComponent:[p substringFromIndex:1]];
}

static void dumpWindows(void) {
    mlog(@"=== DUMP début (%lu fenêtres) ===", (unsigned long)NSApp.windows.count);
    for (NSWindow *win in NSApp.windows) {
        mlog(@"WINDOW %@ | frame=%@ | visible=%d | title=%@",
             NSStringFromClass([win class]), NSStringFromRect(win.frame), win.isVisible, win.title);
        if (win.contentView) {
            NSString *tree = [win.contentView performSelector:NSSelectorFromString(@"_subtreeDescription")];
            mlog(@"TREE: %@", tree);
        }
        NSMutableArray *textViews = [NSMutableArray array];
        collectViews(win.contentView, [NSTextView class], textViews);
        mlog(@"TEXTVIEWS: %lu", (unsigned long)textViews.count);
        for (NSTextView *tv in textViews) {
            mlog(@"  TV %@ | frame=%@ | editable=%d | len=%lu", NSStringFromClass([tv class]),
                 NSStringFromRect(tv.frame), tv.isEditable, (unsigned long)tv.string.length);
        }
        NSMutableArray *dropViews = [NSMutableArray array];
        collectDropViews(win.contentView, dropViews);
        mlog(@"DROPVIEWS: %lu", (unsigned long)dropViews.count);
        for (NSView *dv in dropViews) {
            mlog(@"  DV %@ | frame=%@ | hidden=%d", NSStringFromClass([dv class]),
                 NSStringFromRect(dv.frame), dv.isHiddenOrHasHiddenAncestor);
        }
    }
    mlog(@"=== DUMP fin ===");
}

static BOOL composerInsert(NSString *text) {
    // Chercher le composer dans TOUTES les fenêtres (la key window peut être
    // une vue secondaire sans NSTextView) ; on priorise la key/main window.
    NSMutableArray *windows = [NSMutableArray array];
    NSWindow *key = NSApp.keyWindow;
    NSWindow *main = NSApp.mainWindow;
    if (key) [windows addObject:key];
    if (main && main != key) [windows addObject:main];
    for (NSWindow *w in NSApp.windows) if (w != key && w != main) [windows addObject:w];
    for (NSWindow *win in windows) {
        if (!win.contentView) continue;
        NSMutableArray *textViews = [NSMutableArray array];
        collectViews(win.contentView, [NSTextView class], textViews);
        for (NSTextView *tv in textViews) {
            if (tv.isEditable && tv.isSelectable) {
                [win makeKeyAndOrderFront:nil];
                [win makeFirstResponder:tv];
                [tv setSelectedRange:NSMakeRange(0, tv.string.length)];
                [tv insertText:text replacementRange:NSMakeRange(0, 0)];
                mlog(@"insert: OK (%lu chars) dans %@ (fenêtre %@)", (unsigned long)text.length,
                     NSStringFromClass([tv class]), NSStringFromClass([win class]));
                return YES;
            }
        }
    }
    mlog(@"insert: aucun NSTextView éditable dans %lu fenêtres", (unsigned long)NSApp.windows.count);
    return NO;
}

static NSUInteger composerLen(void) {
    for (NSWindow *win in NSApp.windows) {
        if (!win.contentView) continue;
        NSMutableArray *textViews = [NSMutableArray array];
        collectViews(win.contentView, [NSTextView class], textViews);
        for (NSTextView *tv in textViews) {
            if (tv.isEditable && tv.isSelectable) return tv.string.length;
        }
    }
    return NSNotFound;
}

static BOOL composerSend(void) {
    NSMutableArray *windows = [NSMutableArray array];
    NSWindow *key = NSApp.keyWindow;
    NSWindow *main = NSApp.mainWindow;
    if (key) [windows addObject:key];
    if (main && main != key) [windows addObject:main];
    for (NSWindow *w in NSApp.windows) if (w != key && w != main) [windows addObject:w];
    for (NSWindow *win in windows) {
        if (!win.contentView) continue;
        NSMutableArray *textViews = [NSMutableArray array];
        collectViews(win.contentView, [NSTextView class], textViews);
        for (NSTextView *tv in textViews) {
            if (tv.isEditable && tv.isSelectable) {
                if (tv.string.length == 0) { mlog(@"send: composer vide"); return NO; }
                [win makeKeyAndOrderFront:nil];
                [win makeFirstResponder:tv];
                [tv doCommandBySelector:@selector(insertNewline:)];
                mlog(@"send: insertNewline envoyé au délégué (len avant=%lu)", (unsigned long)tv.string.length);
                return YES;
            }
        }
    }
    mlog(@"send: aucun composer");
    return NO;
}

static BOOL composerAttach(NSArray *rawPaths, NSString **methodOut,
                           CGFloat *heightBeforeOut, CGFloat *heightAfterOut,
                           NSString **stageOut, NSString **errorOut) {
    if (stageOut) *stageOut = @"validation";
    if (![rawPaths isKindOfClass:[NSArray class]] || rawPaths.count == 0 || rawPaths.count > 10) {
        if (errorOut) *errorOut = @"paths : 1 à 10 chemins d'image requis";
        return NO;
    }
    NSMutableArray<NSURL *> *urls = [NSMutableArray arrayWithCapacity:rawPaths.count];
    for (id item in rawPaths) {
        NSString *err = nil;
        if (!isSupportedImageFile(item, &err)) {
            if (errorOut) *errorOut = err ?: @"image invalide";
            return NO;
        }
        [urls addObject:[NSURL fileURLWithPath:(NSString *)item isDirectory:NO]];
    }
    NSMutableArray *windows = [NSMutableArray array];
    NSWindow *key = NSApp.keyWindow;
    NSWindow *main = NSApp.mainWindow;
    if (key) [windows addObject:key];
    if (main && main != key) [windows addObject:main];
    for (NSWindow *w in NSApp.windows) if (w != key && w != main) [windows addObject:w];

    static NSInteger seqCounter = 1;
    // Pasteboard privé : ne touche jamais NSPasteboard.generalPasteboard de l'utilisateur.
    NSPasteboard *pb = [NSPasteboard pasteboardWithUniqueName];
    [pb clearContents];
    BOOL wrote = [pb writeObjects:urls];
    if (!wrote) {
        [pb releaseGlobally];
        if (errorOut) *errorOut = @"écriture pasteboard privé échouée";
        return NO;
    }
    BOOL attached = NO;
    BOOL attemptedDrop = NO;
    NSString *usedMethod = nil;
    for (NSWindow *win in windows) {
        if (!win.contentView) continue;
        NSMutableArray *dropViews = [NSMutableArray array];
        collectDropViews(win.contentView, dropViews);
        if (dropViews.count == 0) continue;
        [dropViews sortUsingComparator:^NSComparisonResult(NSView *a, NSView *b) {
            BOOL hostA = [NSStringFromClass([a class]) containsString:@"AppKitPlatformViewHost"];
            BOOL hostB = [NSStringFromClass([b class]) containsString:@"AppKitPlatformViewHost"];
            if (hostA != hostB) return hostA ? NSOrderedDescending : NSOrderedAscending;
            CGFloat areaA = a.frame.size.width * a.frame.size.height;
            CGFloat areaB = b.frame.size.width * b.frame.size.height;
            if (areaA < areaB) return NSOrderedAscending;
            if (areaA > areaB) return NSOrderedDescending;
            return NSOrderedSame;
        }];
        [win makeKeyAndOrderFront:nil];
        for (NSView *dv in dropViews) {
            if (dv.isHiddenOrHasHiddenAncestor) continue;
            NSPoint mid = NSMakePoint(NSMidX(dv.bounds), NSMidY(dv.bounds));
            NSPoint winPt = [dv convertPoint:mid toView:nil];
            RepriseDraggingInfo *info = [[RepriseDraggingInfo alloc] init];
            info.targetWindow = win;
            info.dragPoint = winPt;
            info.board = pb;
            info.sequence = seqCounter++;
            info.fileURLs = urls;
            info.numberOfValidItemsForDrop = (NSInteger)urls.count;
            info.draggingFormation = NSDraggingFormationDefault;
            NSDragOperation op = NSDragOperationCopy;
            // Dès le premier contact avec une vue de dépôt, tout refus ultérieur est classé « drop ».
            if ([dv respondsToSelector:@selector(draggingEntered:)]) {
                attemptedDrop = YES;
                op = [dv draggingEntered:info];
            }
            if (op == NSDragOperationNone) {
                if ([dv respondsToSelector:@selector(draggingExited:)]) {
                    [dv draggingExited:info];
                }
                continue;
            }
            BOOL prepared = YES;
            if ([dv respondsToSelector:@selector(prepareForDragOperation:)]) {
                prepared = [dv prepareForDragOperation:info];
            }
            if (!prepared) {
                if ([dv respondsToSelector:@selector(draggingExited:)]) {
                    [dv draggingExited:info];
                }
                continue;
            }
            CGFloat hBefore = dv.frame.size.height;
            attemptedDrop = YES;
            BOOL done = [dv performDragOperation:info];
            if (done) {
                if ([dv respondsToSelector:@selector(concludeDragOperation:)]) {
                    [dv concludeDragOperation:info];
                }
                CGFloat hAfter = dv.frame.size.height;
                if (heightBeforeOut) *heightBeforeOut = hBefore;
                if (heightAfterOut) *heightAfterOut = hAfter;
                CGFloat area = dv.frame.size.width * dv.frame.size.height;
                usedMethod = (area < 200000.0) ? @"drag_composer" : @"drag_window";
                attached = YES;
                mlog(@"attach: OK (%lu images) via %@ (area=%.0f, h=%.0f->%.0f)", (unsigned long)urls.count,
                     usedMethod, area, hBefore, hAfter);
                break;
            } else if ([dv respondsToSelector:@selector(draggingExited:)]) {
                [dv draggingExited:info];
            }
        }
        if (attached) break;
    }
    [pb releaseGlobally];
    if (!attached) {
        if (stageOut) *stageOut = attemptedDrop ? @"drop" : @"validation";
        if (errorOut) *errorOut = @"aucune zone de dépôt n'a accepté les images";
        mlog(@"attach: refus (%lu images, stage=%@)", (unsigned long)urls.count,
             attemptedDrop ? @"drop" : @"validation");
        return NO;
    }
    if (methodOut) *methodOut = usedMethod;
    return YES;
}

static void handlePayload(NSDictionary *payload, NSFileHandle *client) {
    NSString *cmd = payload[@"cmd"] ?: @"";
    mlog(@"cmd reçue: %@", cmd);
    NSString *reply;
    if ([cmd isEqualToString:@"dump"]) {
        dumpWindows();
        reply = @"{\"ok\":true,\"note\":\"dump écrit dans le log\"}";
    } else if ([cmd isEqualToString:@"insert"]) {
        BOOL ok = composerInsert(payload[@"text"] ?: @"");
        reply = ok ? @"{\"ok\":true}" : @"{\"ok\":false,\"note\":\"aucun composer\"}";
    } else if ([cmd isEqualToString:@"attach"]) {
        id raw = payload[@"paths"];
        if (!raw && [payload[@"path"] isKindOfClass:[NSString class]]) {
            raw = @[payload[@"path"]];
        }
        NSString *method = nil;
        NSString *stage = nil;
        NSString *err = nil;
        CGFloat hBefore = 0.0, hAfter = 0.0;
        BOOL ok = composerAttach(raw, &method, &hBefore, &hAfter, &stage, &err);
        if (ok) {
            NSUInteger count = [raw isKindOfClass:[NSArray class]] ? ((NSArray *)raw).count : 0;
            // Remarque : AppKit ne permet pas de lire le tableau privé de pièces jointes SwiftUI ;
            // height_before/height_after exposent une télémétrie brute (la mise en page SwiftUI
            // s'effectue au cycle suivant).
            reply = jsonReply(@{
                @"ok": @YES,
                @"attached": @(count),
                @"method": method ?: @"drag",
                @"height_before": @(hBefore),
                @"height_after": @(hAfter),
            });
        } else {
            reply = jsonReply(@{@"ok": @NO, @"stage": stage ?: @"drop", @"note": err ?: @"attach échoué"});
        }
    } else if ([cmd isEqualToString:@"send"]) {
        BOOL ok = composerSend();
        reply = ok ? @"{\"ok\":true,\"note\":\"insertNewline passé au délégué\"}"
                   : @"{\"ok\":false,\"note\":\"composer vide ou absent\"}";
    } else if ([cmd isEqualToString:@"len"]) {
        NSUInteger l = composerLen();
        reply = [NSString stringWithFormat:@"{\"ok\":true,\"len\":%lu}", (unsigned long)l];
    } else if ([cmd isEqualToString:@"ping"]) {
        reply = [NSString stringWithFormat:@"{\"ok\":true,\"pid\":%d}", (int)getpid()];
    } else {
        reply = @"{\"ok\":false,\"note\":\"cmd inconnue (dump|insert|attach|send|len|ping)\"}";
    }
    [client writeData:[(NSString *)[reply stringByAppendingString:@"\n"] dataUsingEncoding:NSUTF8StringEncoding]];
}

static void startListener(void) {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        NSString *sockPath = SockPath();
        if (!ensureRunDir([sockPath stringByDeletingLastPathComponent])) {
            mlog(@"dossier d'exécution refusé (lien, propriétaire ou mode ≠ 0700) : %@", [sockPath stringByDeletingLastPathComponent]);
            return;
        }
        if (strlen(sockPath.fileSystemRepresentation) >= sizeof(((struct sockaddr_un *)0)->sun_path)) {
            mlog(@"chemin de socket trop long pour sun_path : %@", sockPath);
            return;
        }
        unlink(sockPath.fileSystemRepresentation);
        int fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) { mlog(@"socket: errno=%d", errno); return; }
        struct sockaddr_un addr;
        memset(&addr, 0, sizeof(addr));
        addr.sun_family = AF_UNIX;
        strncpy(addr.sun_path, sockPath.fileSystemRepresentation, sizeof(addr.sun_path) - 1);
        mode_t previousMask = umask(0077);
        int bound = bind(fd, (struct sockaddr *)&addr, sizeof(addr));
        umask(previousMask);
        if (bound != 0) { mlog(@"bind: errno=%d", errno); return; }
        chmod(sockPath.fileSystemRepresentation, 0600);
        listen(fd, 4);
        mlog(@"listener prêt sur %@", sockPath);
        while (true) {
            int cfd = accept(fd, NULL, NULL);
            if (cfd < 0) continue;
            NSFileHandle *client = [[NSFileHandle alloc] initWithFileDescriptor:cfd closeOnDealloc:YES];
            NSMutableData *buf = [NSMutableData data];
            NSData *chunk;
            while (true) {
                @try { chunk = [client availableData]; } @catch (NSException *_) { break; }
                if (chunk.length == 0) break;
                [buf appendData:chunk];
                if (memchr(chunk.bytes, '\n', chunk.length)) break;
            }
            NSDictionary *payload = nil;
            NSString *line = [[NSString alloc] initWithData:buf encoding:NSUTF8StringEncoding];
            line = [line stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            if (line.length) {
                NSData *json = [line dataUsingEncoding:NSUTF8StringEncoding];
                payload = [NSJSONSerialization JSONObjectWithData:json options:0 error:nil];
                if (![payload isKindOfClass:[NSDictionary class]]) payload = nil;
            }
            // #558 (18/12, Meta AI 18.1) : NSFileHandle lève NSFileHandleOperationException
            // sur un client déjà déconnecté (read/write/close) — observable quand metaaid
            // sonde la socket et referme aussitôt. Une exception non attrapée tue toute
            // l'app (preuve : stack __startListener_block_invoke_2 dans le log système).
            // Toutes les opérations NSFileHandle du cycle client sont protégées.
            @try {
                dispatch_sync(dispatch_get_main_queue(), ^{
                    if (payload) handlePayload(payload, client);
                    else {
                        @try {
                            [client writeData:[@"{\"ok\":false,\"note\":\"json invalide\"}\n" dataUsingEncoding:NSUTF8StringEncoding]];
                        } @catch (NSException *_) {}
                    }
                });
            } @catch (NSException *_) {}
            @try { [client closeFile]; } @catch (NSException *_) {}
        }
    });
}

__attribute__((constructor))
static void metaai_reprise_init(void) {
    // #558 (18/12, Meta AI 18.1) : mort en SIGPIPE ~10-14 s observée uniquement
    // avec la dylib injectée (l'originale et la copie au vrai Sparkle vivent).
    // Un sous-système réarme SIGPIPE à SIG_DFL et écrit dans un pipe fermé.
    // Foundation l'ignore normalement : on force l'ignorance en tête.
    signal(SIGPIPE, SIG_IGN);
    mlog(@"dylib injectée dans pid=%d bundle=%@ main=%d", (int)getpid(),
         [[NSBundle mainBundle] bundleIdentifier] ?: @"(aucun)", isMainAppProcess());
    if (!isMainAppProcess()) return;  // helpers : rien à faire
    // #558 : l'app inactive est éligible à la terminaison automatique AppKit
    // (mesuré 15/12 : mort silencieuse en quelques minutes, relance = ~20-25 s
    // avant injection). On demande explicitement la résidence : le listener
    // doit rester prêt en permanence, et la relance de secours reste assurée
    // par le chien de garde metaaid en cas de mort réelle.
    // #558 (réouverture 18/12) : disableAutomaticTermentation est un compteur
    // ponctuel qu'AppKit écrase à son init tardive ("Enabling automatic
    // termination support" mesuré ~30 s après le lancement, APRÈS tout appel
    // du constructeur et du handler). Le remède durable est une activité
    // NSProcessInfo persistante : le jeton vit tant que le process vit et
    // AppKit ne peut pas le révoquer.
    static id activityToken = nil;
    if (activityToken == nil) {
        activityToken = [[NSProcessInfo processInfo]
            beginActivityWithOptions:NSActivityAutomaticTerminationDisabled
                              reason:@"metaai-trigger-listener (#558)"];
    }
    void (^fire)(void) = ^{
        mlog(@"app prête (pid=%d) — lancement listener", (int)getpid()); startListener();
    };
    if ([NSThread isMainThread] && NSApp && NSApp.running) {
        dispatch_async(dispatch_get_main_queue(), fire);
    } else {
        [NSNotificationCenter.defaultCenter addObserverForName:NSApplicationDidFinishLaunchingNotification
                                                        object:nil queue:nil
                                                    usingBlock:^(NSNotification *_) { fire(); }];
    }
}
