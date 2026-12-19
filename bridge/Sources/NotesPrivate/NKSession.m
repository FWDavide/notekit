// Every private call notekit makes into NotesShared and NotesUI.
//
// Each step was measured against a copy of the store before it was used here:
// the edit block recipe, the U+FFFC carrying an ICTTAttachment, the hashtag
// constructor, which made a tag identical, column for column, to one Notes.app
// typed, and the View As setter, which made a size identical to one set in
// Notes.app and uploaded.

#import "NotesPrivate.h"
#import <AppKit/AppKit.h>
#import <CommonCrypto/CommonDigest.h>
#import <CoreData/CoreData.h>
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dlfcn.h>

#pragma clang diagnostic ignored "-Warc-performSelector-leaks"
#define CALL(o, s) [(o) performSelector:NSSelectorFromString(@s)]
#define CALL1(o, s, a) [(o) performSelector:NSSelectorFromString(@s) withObject:(a)]

NSErrorDomain const NKErrorDomain = @"notekit.native";

static NSString *const kHashtagUTI = @"com.apple.notes.inlinetextattachment.hashtag";
static NSString *const kNoteLinkUTI = @"com.apple.notes.inlinetextattachment.link";

// What a size may be set on: notekit's images (db.IMAGE_UTIS) and link
// previews, the attachments a paste recreates.
static NSSet<NSString *> *NKSizedUTIs(void) {
    return [NSSet setWithArray:@[@"public.png", @"public.jpeg", @"public.heic", @"public.heif",
                                 @"public.tiff", @"org.webmproject.webp", @"com.compuserve.gif",
                                 @"public.url"]];
}

static NSError *NKMakeError(NKErrorCode code, NSString *message) {
    return [NSError errorWithDomain:NKErrorDomain code:code
                           userInfo:@{NSLocalizedDescriptionKey: message}];
}

#define FAIL(code, ...) do { \
    if (error) *error = NKMakeError((code), [NSString stringWithFormat:__VA_ARGS__]); \
    return nil; } while (0)

// ---- the manifest -----------------------------------------------------------
//
// Every class and selector called below, with the type encoding recorded on
// 26A434 and again on 26B131, where all of them were unchanged. A missing one
// or a changed encoding refuses the whole helper: a macOS update that moves the
// ground is a clean refusal, never a call into a method with a new meaning.

typedef struct { char kind; const char *cls; const char *sel; const char *enc; } NKEntry;

static const NKEntry kManifest[] = {
    {'+', "ICPaths", "setApplicationDocumentsURL:", "v24@0:8@16"},
    {'+', "ICPaths", "persistentStoreURL", "@16@0:8"},
    {'+', "ICNoteContext", "startSharedContextWithOptions:", "v24@0:8Q16"},
    {'+', "ICNoteContext", "sharedContext", "@16@0:8"},
    {'-', "ICNoteContext", "managedObjectContext", "@16@0:8"},
    {'+', "ICNote", "noteWithIdentifier:context:", "@32@0:8@16@24"},
    {'-', "ICNote", "setCurrentReplicaID:", "v24@0:8@16"},
    {'-', "ICNote", "attributedString", "@16@0:8"},
    {'-', "ICNote", "textStorage", "@16@0:8"},
    {'-', "ICNote", "mergeableString", "@16@0:8"},
    {'-', "ICNote", "updateModificationDateAndChangeCount", "v16@0:8"},
    {'-', "ICNote", "needsToBePushedToCloud", "B16@0:8"},
    {'-', "ICNote", "isSharedViaICloud", "B16@0:8"},
    {'+', "ICInlineAttachment",
     "newHashtagAttachmentWithIdentifier:hashtagText:creatingHashtagIfNecessary:note:parentAttachment:",
     "@52@0:8@16@24B32@36@44"},
    {'-', "ICInlineAttachment", "setCurrentReplicaID:", "v24@0:8@16"},
    {'-', "ICInlineAttachment", "altText", "@16@0:8"},
    {'-', "ICInlineAttachment", "tokenContentIdentifier", "@16@0:8"},
    {'-', "ICTTAttachment", "setAttachmentIdentifier:", "v24@0:8@16"},
    {'-', "ICTTAttachment", "setAttachmentUTI:", "v24@0:8@16"},
    {'-', "ICTextController", "init", "@16@0:8"},
    {'-', "ICTTTextStorage", "setStyler:", "v24@0:8@16"},
    {'-', "ICTTTextStorage", "editWithAttributeOptions:usingBlock:", "v32@0:8Q16@?24"},
    {'-', "ICTTTextStorage", "fixupAfterEditing", "v16@0:8"},
    {'-', "ICTTMergeableAttributedString", "replicaUUID", "@16@0:8"},
    {'-', "ICAttachment", "setCurrentReplicaID:", "v24@0:8@16"},
    {'-', "ICAttachment", "preferredViewSize", "s16@0:8"},
    {'-', "ICAttachment", "setPreferredViewSize:", "v20@0:8s16"},
    {'-', "ICHashtag", "unmarkForDeletion", "v16@0:8"},
    {'+', "ICInlineAttachment", "newLinkAttachmentWithIdentifier:toNote:fromNote:parentAttachment:",
     "@48@0:8@16@24@32@40"},
    {'+', "ICTTParagraphStyle", "paragraphStyleNamed:", "@20@0:8I16"},
    {'-', "ICTTParagraphStyle", "isChecklist", "B16@0:8"},
    {'-', "ICTTParagraphStyle", "todo", "@16@0:8"},
    {'-', "ICTTParagraphStyle", "style", "I16@0:8"},
    {'-', "ICTTParagraphStyle", "setTodo:", "v24@0:8@16"},
    {'-', "ICTTTodo", "done", "B16@0:8"},
    {'-', "ICTTTodo", "todoWithDone:", "@20@0:8B16"},
    {'-', "ICTextController", "setDone:range:inTextStorage:", "B44@0:8B16{_NSRange=QQ}20@36"},
    {'-', "ICTextController", "setTextStyle:range:inTextStorage:", "q44@0:8I16{_NSRange=QQ}20@36"},
    {'+', "ICNote", "newEmptyNoteInFolder:", "@24@0:8@16"},
    {'-', "ICTTMergeableString", "setReplicaUUID:", "v24@0:8@16"},
    {'+', "ICFolder", "folderWithIdentifier:context:", "@32@0:8@16@24"},
    {'-', "ICFolder", "isTrashFolder", "B16@0:8"},
    {'-', "ICFolder", "isSmartFolder", "B16@0:8"},
    {'-', "ICNoteContainer", "isSharedViaICloud", "B16@0:8"},
    {'-', "ICNote", "addAttachmentWithFileURL:", "@24@0:8@16"},
    {'-', "ICNote", "attachmentWithIdentifier:", "@24@0:8@16"},
    {'+', "ICAttachment", "typeUTIIsImage:", "B24@0:8@16"},
    {'+', "ICAttachment", "deleteAttachment:", "v24@0:8@16"},
    {'+', "ICAttachment", "undeleteAttachment:", "v24@0:8@16"},
    {'+', "ICAttachment", "purgeAttachment:", "v24@0:8@16"},
    {'-', "ICMedia", "mediaURL", "@16@0:8"},
    {'-', "ICTTAttachment", "attachmentIdentifier", "@16@0:8"},
    {'-', "ICTTAttachment", "setAttachmentIdentifier:", "v24@0:8@16"},
    {'-', "ICTTAttachment", "setAttachmentUTI:", "v24@0:8@16"},
    {'+', "ICAccount", "accountUtilities", "@16@0:8"},
    {'-', "ICAccountUtilities", "applicationDocumentsURLForAccountIdentifier:", "@24@0:8@16"},
    {'-', "ICAccountUtilities", "applicationDataContainerURLForAccountIdentifier:", "@24@0:8@16"},
    {'-', "ICAccountUtilities", "temporaryDirectoryURLForAccountIdentifier:", "@24@0:8@16"},
};

//: Notes' body text style (ICTTParagraphStyle's style 3). Each call to
//: paragraphStyleNamed: gives a style with a fresh UUID, and every paragraph
//: Notes writes has its own, so each new paragraph gets its own call.
static const unsigned kBodyStyle = 3;
//: A checklist item (style 103). paragraphStyleNamed: gives it a fresh todo,
//: not ticked, with its own identity, as Notes gives each new item.
static const unsigned kChecklistStyle = 103;
//: A note's title line (style 0), as Notes styles the first line of a note.
static const unsigned kTitleStyle = 0;

static BOOL NKLoadFrameworks(NSError **error) {
    for (NSString *fw in @[@"NotesShared", @"NotesUI"]) {
        NSString *path = [NSString stringWithFormat:
            @"/System/Library/PrivateFrameworks/%@.framework/%@", fw, fw];
        if (!dlopen(path.fileSystemRepresentation, RTLD_NOW)) {
            if (error) *error = NKMakeError(NKErrorFrameworkMissing,
                [NSString stringWithFormat:@"cannot load %@", fw]);
            return NO;
        }
    }
    return YES;
}

static NSString *NKSHA256(NSString *text) {
    NSData *data = [text dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    NSMutableString *hex = [NSMutableString stringWithCapacity:CC_SHA256_DIGEST_LENGTH * 2];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) [hex appendFormat:@"%02x", digest[i]];
    return hex;
}

static NSString *NKResolved(NSURL *url) {
    return url.URLByResolvingSymlinksInPath.path ?: @"";
}

@implementation NKSession {
    NSManagedObjectContext *_moc;
    NSUUID *_replica;
    NSString *_root;
}

+ (nullable NSDictionary *)preflight:(NSError **)error {
    if (!NKLoadFrameworks(error)) return nil;
    NSMutableArray *problems = [NSMutableArray array];
    for (size_t i = 0; i < sizeof(kManifest) / sizeof(kManifest[0]); i++) {
        NKEntry e = kManifest[i];
        Class c = NSClassFromString(@(e.cls));
        Method m = !c ? NULL : e.kind == '+'
            ? class_getClassMethod(c, sel_registerName(e.sel))
            : class_getInstanceMethod(c, sel_registerName(e.sel));
        const char *found = m ? method_getTypeEncoding(m) : NULL;
        if (!found || strcmp(found, e.enc) != 0) {
            [problems addObject:[NSString stringWithFormat:@"%c[%s %s] %s, recorded %s",
                e.kind, e.cls, e.sel, found ?: "missing", e.enc]];
        }
    }
    NSBundle *shared = [NSBundle bundleWithPath:@"/System/Library/PrivateFrameworks/NotesShared.framework"];
    NSDictionary *report = @{
        @"entries": @(sizeof(kManifest) / sizeof(kManifest[0])),
        @"problems": problems,
        @"notes_shared": [NSString stringWithFormat:@"%@ (%@)",
            shared.infoDictionary[@"CFBundleShortVersionString"] ?: @"?",
            shared.infoDictionary[@"CFBundleVersion"] ?: @"?"],
    };
    if (problems.count) {
        if (error) *error = NKMakeError(NKErrorManifestMismatch,
            [NSString stringWithFormat:@"%lu manifest entr(ies) changed: %@",
             (unsigned long)problems.count, problems.firstObject]);
        return nil;
    }
    return report;
}

- (nullable instancetype)initWithStoreDirectory:(nullable NSURL *)directory
                                      replicaID:(NSUUID *)replicaID
                                          error:(NSError **)error {
    if (!(self = [super init])) return nil;
    if (![NKSession preflight:error]) return nil;
    _replica = replicaID;
    _root = directory
        ? NKResolved(directory)
        : NKResolved([NSURL fileURLWithPath:[NSHomeDirectory()
            stringByAppendingPathComponent:@"Library/Group Containers/group.com.apple.notes"]]);

    // Core Data creates an empty store where none exists, and a path check
    // alone then passes, so the file must be there first.
    if (![NSFileManager.defaultManager fileExistsAtPath:
            [_root stringByAppendingPathComponent:@"NoteStore.sqlite"]]) {
        FAIL(NKErrorStoreRefused, @"no NoteStore.sqlite in %@", _root);
    }
    // Notes.app may be running: a write is made beside it, the way its own
    // extensions write, and Notes uploads it on its own. Nothing here nudges
    // it: the AppleScript move other tools
    // use marks a tag only the moved note holds for deletion.
    if (directory) {
        CALL1(NSClassFromString(@"ICPaths"), "setApplicationDocumentsURL:",
              [NSURL fileURLWithPath:_root isDirectory:YES]);
        // Account folders (Media, Previews and the rest) come from the
        // account utilities, not from the store path, so on a copy they would
        // land in the live container. One subclass of that
        // instance keeps them in the copy; an image write also checks where
        // its media file went.
        id utilities = CALL(NSClassFromString(@"ICAccount"), "accountUtilities");
        if (utilities && ![NSStringFromClass([utilities class]) isEqual:@"NKCopyAccountUtilities"]) {
            Class sub = objc_allocateClassPair([utilities class], "NKCopyAccountUtilities", 0);
            if (sub) {
                NSURL *docs = [NSURL fileURLWithPath:_root isDirectory:YES];
                NSURL *data = [docs URLByAppendingPathComponent:@"AppData" isDirectory:YES];
                NSURL *temp = [docs URLByAppendingPathComponent:@"tmp" isDirectory:YES];
                class_addMethod(sub, NSSelectorFromString(@"applicationDocumentsURLForAccountIdentifier:"),
                                imp_implementationWithBlock(^id(id me, id a) { return docs; }), "@24@0:8@16");
                class_addMethod(sub, NSSelectorFromString(@"applicationDataContainerURLForAccountIdentifier:"),
                                imp_implementationWithBlock(^id(id me, id a) { return data; }), "@24@0:8@16");
                class_addMethod(sub, NSSelectorFromString(@"temporaryDirectoryURLForAccountIdentifier:"),
                                imp_implementationWithBlock(^id(id me, id a) { return temp; }), "@24@0:8@16");
                objc_registerClassPair(sub);
                object_setClass(utilities, sub);
            }
        }
        if (![NSStringFromClass([CALL(NSClassFromString(@"ICAccount"), "accountUtilities") class])
                isEqual:@"NKCopyAccountUtilities"]) {
            FAIL(NKErrorStoreRefused, @"the account folders could not be kept in %@", _root);
        }
    }
    if (![NKResolved(CALL(NSClassFromString(@"ICPaths"), "persistentStoreURL")) hasPrefix:_root]) {
        FAIL(NKErrorStoreRefused, @"the store would open outside %@", _root);
    }
    @try {
        Class C = NSClassFromString(@"ICNoteContext");
        ((void (*)(id, SEL, unsigned long long))objc_msgSend)(
            C, NSSelectorFromString(@"startSharedContextWithOptions:"), 0);
        _moc = CALL(CALL(C, "sharedContext"), "managedObjectContext");
    } @catch (NSException *e) {
        FAIL(NKErrorException, @"%@: %@", e.name, e.reason);
    }
    if (!_moc) FAIL(NKErrorStoreRefused, @"no managed object context");
    for (NSPersistentStore *s in _moc.persistentStoreCoordinator.persistentStores) {
        if (![NKResolved(s.URL) hasPrefix:_root]) {
            FAIL(NKErrorStoreRefused, @"a store outside %@ is open: %@", _root, s.URL.path);
        }
    }
    NSEntityDescription *noteEntity =
        _moc.persistentStoreCoordinator.managedObjectModel.entitiesByName[@"ICNote"];
    if (!noteEntity.attributesByName[@"isPasswordProtected"]) {
        FAIL(NKErrorManifestMismatch, @"ICNote has no isPasswordProtected attribute");
    }
    return self;
}

- (nullable id)noteWithUUID:(NSString *)uuid error:(NSError **)error {
    id note = ((id (*)(id, SEL, id, id))objc_msgSend)(NSClassFromString(@"ICNote"),
        NSSelectorFromString(@"noteWithIdentifier:context:"), uuid.uppercaseString, _moc);
    if (!note) FAIL(NKErrorNoteNotFound, @"no note %@", uuid);
    // Before anything reads the mergeable string or the text storage, so every
    // character this session writes carries notekit's replica.
    CALL1(note, "setCurrentReplicaID:", _replica);
    if ([[note valueForKey:@"isPasswordProtected"] boolValue]) {
        FAIL(NKErrorNoteRefused, @"the note is password protected");
    }
    if (((BOOL (*)(id, SEL))objc_msgSend)(note, NSSelectorFromString(@"isSharedViaICloud"))) {
        FAIL(NKErrorNoteRefused, @"the note is shared");
    }
    return note;
}

- (NSDictionary *)stateOf:(id)note {
    NSString *text = [CALL(note, "attributedString") string] ?: @"";
    return @{
        @"length": @(text.length),
        @"sha256": NKSHA256(text),
        @"needs_push": @(((BOOL (*)(id, SEL))objc_msgSend)(note, NSSelectorFromString(@"needsToBePushedToCloud"))),
    };
}

- (nullable NSDictionary *)describeNote:(NSString *)uuid error:(NSError **)error {
    @try {
        id note = [self noteWithUUID:uuid error:error];
        if (!note) return nil;
        NSDictionary *state = [self stateOf:note];
        [_moc rollback];
        return state;
    } @catch (NSException *e) {
        [_moc rollback];
        FAIL(NKErrorException, @"%@: %@", e.name, e.reason);
    }
}

- (nullable NSDictionary *)finishNote:(NSString *)uuid
                                 tags:(NSArray<NSDictionary *> *)tags
                                links:(NSArray<NSDictionary *> *)links
                                sizes:(NSArray<NSDictionary *> *)sizes
                  expectingTextSHA256:(NSString *)sha
                                error:(NSError **)error {
    @try {
        id note = [self noteWithUUID:uuid error:error];
        if (!note) return nil;
        NSString *text = [CALL(note, "attributedString") string] ?: @"";
        if (![NKSHA256(text) isEqualToString:sha.lowercaseString]) {
            [_moc rollback];
            FAIL(NKErrorPreconditionFailed,
                 @"the note's text is not the text the edit was planned against");
        }

        // Validate everything, then mutate.
        NSMutableArray<NSDictionary *> *plan = [NSMutableArray array];
        NSCharacterSet *space = NSCharacterSet.whitespaceAndNewlineCharacterSet;
        for (NSDictionary *t in tags) {
            NSString *name = t[@"name"], *target = t[@"target"];
            if (![name isKindOfClass:NSString.class] || name.length < 2 || ![name hasPrefix:@"#"]
                || [name rangeOfCharacterFromSet:space].location != NSNotFound) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"not a tag name: %@", name);
            }
            if (![target isKindOfClass:NSString.class] || !target.length) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"an empty target for %@", name);
            }
            NSRange first = [text rangeOfString:target];
            NSRange again = first.location == NSNotFound ? first
                : [text rangeOfString:target options:0
                                range:NSMakeRange(NSMaxRange(first), text.length - NSMaxRange(first))];
            if (first.location == NSNotFound || again.location != NSNotFound) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"the target for %@ is not in the note exactly once", name);
            }
            [plan addObject:@{@"kind": @"tag", @"name": name,
                              @"range": [NSValue valueWithRange:first]}];
        }
        // Each note-link: a target string once in the note, and a live note
        // of the same account to point at, never this note itself.
        for (NSDictionary *l in links) {
            NSString *to = l[@"note"], *target = l[@"target"];
            if (![to isKindOfClass:NSString.class] || ![[NSUUID alloc] initWithUUIDString:to]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"a note-link needs the UUID of the note it points at");
            }
            if (![target isKindOfClass:NSString.class] || !target.length) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"an empty target for the link to %@", to);
            }
            NSRange first = [text rangeOfString:target];
            NSRange again = first.location == NSNotFound ? first
                : [text rangeOfString:target options:0
                                range:NSMakeRange(NSMaxRange(first), text.length - NSMaxRange(first))];
            if (first.location == NSNotFound || again.location != NSNotFound) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"the target for the link to %@ is not in the note exactly once", to);
            }
            id toNote = ((id (*)(id, SEL, id, id))objc_msgSend)(NSClassFromString(@"ICNote"),
                NSSelectorFromString(@"noteWithIdentifier:context:"), to.uppercaseString, _moc);
            if (!toNote || [[toNote valueForKey:@"markedForDeletion"] boolValue]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"no live note %@ to link to", to);
            }
            if (toNote == note) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"a note-link to the note itself");
            }
            if ([toNote valueForKey:@"account"] != [note valueForKey:@"account"]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"note %@ is in another account", to);
            }
            [plan addObject:@{@"kind": @"link", @"note": to.uppercaseString, @"to": toNote,
                              @"range": [NSValue valueWithRange:first]}];
        }
        [plan sortUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
            NSUInteger x = [a[@"range"] rangeValue].location, y = [b[@"range"] rangeValue].location;
            return x < y ? NSOrderedAscending : x > y ? NSOrderedDescending : NSOrderedSame;
        }];
        for (NSUInteger i = 1; i < plan.count; i++) {
            if (NSMaxRange([plan[i - 1][@"range"] rangeValue]) > [plan[i][@"range"] rangeValue].location) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"two targets overlap");
            }
        }

        // Each size: an image or link preview of this very note, not deleted,
        // named once, set to Large or Small. Medium is refused until it is
        // measured: Notes offered an image only Small and Large.
        NSMutableArray<NSDictionary *> *sizing = [NSMutableArray array];
        NSMutableSet<NSString *> *seen = [NSMutableSet set];
        NSEntityDescription *attEntity =
            _moc.persistentStoreCoordinator.managedObjectModel.entitiesByName[@"ICAttachment"];
        if (sizes.count && (!attEntity.attributesByName[@"typeUTI"]
                            || !attEntity.attributesByName[@"markedForDeletion"]
                            || !attEntity.relationshipsByName[@"note"])) {
            [_moc rollback];
            FAIL(NKErrorManifestMismatch, @"ICAttachment lacks typeUTI, markedForDeletion or note");
        }
        for (NSDictionary *s in sizes) {
            NSString *ident = s[@"attachment"];
            NSNumber *size = s[@"size"];
            if (![ident isKindOfClass:NSString.class] || ![size isKindOfClass:NSNumber.class]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"a size needs an attachment identifier and a size");
            }
            short want = size.shortValue;
            if (want != 0 && want != 1) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"size %d is not offered: only 0, Large, and 1, Small", want);
            }
            if ([seen containsObject:ident.uppercaseString]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"attachment %@ is sized twice", ident);
            }
            [seen addObject:ident.uppercaseString];
            NSFetchRequest *fr = [NSFetchRequest fetchRequestWithEntityName:@"ICAttachment"];
            fr.predicate = [NSPredicate predicateWithFormat:@"identifier ==[c] %@", ident];
            NSError *fetchError = nil;
            NSArray *found = [_moc executeFetchRequest:fr error:&fetchError];
            if (found.count != 1) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"%lu attachment(s) are %@, not one",
                     (unsigned long)found.count, ident);
            }
            id att = found.firstObject;
            if ([att valueForKey:@"note"] != note) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"attachment %@ is not in this note", ident);
            }
            if ([[att valueForKey:@"markedForDeletion"] boolValue]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"attachment %@ is deleted", ident);
            }
            NSString *uti = [att valueForKey:@"typeUTI"];
            if (![NKSizedUTIs() containsObject:uti ?: @""]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"attachment %@ is %@, not an image or link preview",
                     ident, uti);
            }
            [sizing addObject:@{@"attachment": att, @"identifier": ident, @"size": @(want)}];
        }
        if (!plan.count && !sizing.count) {
            [_moc rollback];
            FAIL(NKErrorExpectationFailed, @"nothing to finish: no tags, links or sizes");
        }
        if (plan.count) {
            NSString *writer = [CALL(CALL(note, "mergeableString"), "replicaUUID") UUIDString];
            if (![writer isEqualToString:_replica.UUIDString]) {
                [_moc rollback];
                FAIL(NKErrorReplicaMismatch, @"the edit would be written as %@", writer);
            }
        }

        // Make every tag's and note-link's attachment, then place every
        // character in one edit block, last first, so the earlier ranges are
        // still where the plan put them.
        NSMutableArray *placed = [NSMutableArray array];
        if (plan.count) {
            NSMutableArray<NSDictionary *> *made = [NSMutableArray array];
            NSMutableArray<NSAttributedString *> *objects = [NSMutableArray array];
            unichar fffc = 0xFFFC;
            for (NSDictionary *p in plan) {
                BOOL isLink = [p[@"kind"] isEqualToString:@"link"];
                id inline_ = isLink
                    ? ((id (*)(id, SEL, id, id, id, id))objc_msgSend)(
                        NSClassFromString(@"ICInlineAttachment"),
                        NSSelectorFromString(@"newLinkAttachmentWithIdentifier:toNote:fromNote:parentAttachment:"),
                        NSUUID.UUID.UUIDString, p[@"to"], note, nil)
                    : ((id (*)(id, SEL, id, id, BOOL, id, id))objc_msgSend)(
                        NSClassFromString(@"ICInlineAttachment"),
                        NSSelectorFromString(@"newHashtagAttachmentWithIdentifier:hashtagText:creatingHashtagIfNecessary:note:parentAttachment:"),
                        NSUUID.UUID.UUIDString, p[@"name"], YES, note, nil);
                if (!inline_) {
                    [_moc rollback];
                    FAIL(NKErrorExpectationFailed, @"Notes would not make %@",
                         isLink ? [@"a link to " stringByAppendingString:p[@"note"]]
                                : [@"a tag called " stringByAppendingString:p[@"name"]]);
                }
                CALL1(inline_, "setCurrentReplicaID:", _replica);
                id tt = [NSClassFromString(@"ICTTAttachment") new];
                CALL1(tt, "setAttachmentIdentifier:", [inline_ valueForKey:@"identifier"]);
                CALL1(tt, "setAttachmentUTI:", isLink ? kNoteLinkUTI : kHashtagUTI);
                [objects addObject:[[NSAttributedString alloc]
                    initWithString:[NSString stringWithCharacters:&fffc length:1]
                        attributes:@{NSAttachmentAttributeName: tt}]];
                NSMutableDictionary *m = [@{
                    @"kind": p[@"kind"],
                    @"identifier": [inline_ valueForKey:@"identifier"] ?: @"",
                    @"alt_text": CALL(inline_, "altText") ?: @"",
                    @"token": CALL(inline_, "tokenContentIdentifier") ?: @"",
                } mutableCopy];
                if (isLink) m[@"note"] = p[@"note"]; else m[@"name"] = p[@"name"];
                [made addObject:m];
            }
            id storage = CALL(note, "textStorage");
            id styler = [NSClassFromString(@"ICTextController") new];
            CALL1(storage, "setStyler:", styler);
            ((void (*)(id, SEL, unsigned long long, void (^)(void)))objc_msgSend)(storage,
                NSSelectorFromString(@"editWithAttributeOptions:usingBlock:"), 0, ^{
                    for (NSInteger i = (NSInteger)plan.count - 1; i >= 0; i--) {
                        [(NSMutableAttributedString *)storage
                            replaceCharactersInRange:[plan[i][@"range"] rangeValue]
                                withAttributedString:objects[i]];
                    }
                });
            CALL(storage, "fixupAfterEditing");
            CALL1(storage, "setStyler:", nil);
            CALL(note, "updateModificationDateAndChangeCount");

            // Check before saving: each tag's character is where the plan said.
            NSString *after = [CALL(note, "attributedString") string] ?: @"";
            NSUInteger shift = 0;
            for (NSUInteger i = 0; i < plan.count; i++) {
                NSRange r = [plan[i][@"range"] rangeValue];
                NSUInteger at = r.location - shift;
                if (at >= after.length || [after characterAtIndex:at] != fffc) {
                    [_moc rollback];
                    FAIL(NKErrorExpectationFailed, @"the %@ %@ did not land where planned",
                         plan[i][@"kind"], plan[i][@"name"] ?: plan[i][@"note"]);
                }
                NSMutableDictionary *m = [made[i] mutableCopy];
                m[@"offset"] = @(at);
                [placed addObject:m];
                shift += r.length - 1;
            }
        }

        // Each size as notekit's replica, as measured: the register and
        // the user-specific upload flag, and nothing else on the attachment but
        // minimumSupportedNotesVersion, which the setter itself raises on an
        // attachment made by an older Notes, since View As needs a newer one
        // (found by the copy test on this account's older images).
        NSSet *sizeKeys = [NSSet setWithArray:@[@"mergeablePreferredViewSize",
                                                @"needsToSaveUserSpecificRecord",
                                                @"minimumSupportedNotesVersion"]];
        NSMutableArray *sized = [NSMutableArray array];
        SEL getSize = NSSelectorFromString(@"preferredViewSize");
        SEL setSize = NSSelectorFromString(@"setPreferredViewSize:");
        for (NSDictionary *s in sizing) {
            id att = s[@"attachment"];
            short want = [s[@"size"] shortValue];
            CALL1(att, "setCurrentReplicaID:", _replica);
            ((void (*)(id, SEL, short))objc_msgSend)(att, setSize, want);
            short now = ((short (*)(id, SEL))objc_msgSend)(att, getSize);
            NSSet *changed = [NSSet setWithArray:[[att changedValues] allKeys]];
            if (now != want || ![changed isSubsetOfSet:sizeKeys]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"sizing %@ changed %@, not just its size",
                     s[@"identifier"], [changed.allObjects componentsJoinedByString:@","]);
            }
            [sized addObject:@{@"identifier": s[@"identifier"], @"size": @(now)}];
        }

        // The shared context is the view context, which runs on the main
        // queue: saved anywhere else it deadlocks. The helper's
        // top-level code runs on the main thread, and this keeps it that way.
        if (!NSThread.isMainThread) {
            [_moc rollback];
            FAIL(NKErrorSaveFailed, @"the save would not run on the main thread");
        }
        NSError *saveError = nil;
        if (![_moc save:&saveError]) {
            [_moc rollback];
            FAIL(NKErrorSaveFailed, @"%@", saveError.localizedDescription ?: @"save failed");
        }
        NSMutableDictionary *out = [[self stateOf:note] mutableCopy];
        out[@"tags"] = [placed filteredArrayUsingPredicate:
            [NSPredicate predicateWithFormat:@"kind == 'tag'"]];
        out[@"links"] = [placed filteredArrayUsingPredicate:
            [NSPredicate predicateWithFormat:@"kind == 'link'"]];
        out[@"sizes"] = sized;
        out[@"replica"] = [CALL(CALL(note, "mergeableString"), "replicaUUID") UUIDString] ?: @"";
        return out;
    } @catch (NSException *e) {
        [_moc rollback];
        FAIL(NKErrorException, @"%@: %@. Nothing was saved.", e.name, e.reason);
    }
}

// Text edits through Notes' own edit recipe, in one save: each
// operation replaces a range of the planned text with runs of new text, each
// run with its link, or sets or clears the link on a range. Ranges are UTF-16
// offsets into the text the edit was planned against, and every one is checked
// before anything changes: inside the text, not overlapping, the old text
// exactly as planned, and never an attachment character, so no attachment is
// ever orphaned here. The result is checked against the planned text's SHA-256
// before the save. Every inserted character gets a paragraph style, as every
// character Notes writes has one (left without, the next edit's fixup gives it
// one, and that reads as a change outside that edit). A run joins an existing
// paragraph, with that paragraph's own style object, by naming a character of
// it: "before" the one before the operation, "old" the first one it replaces,
// "after" the one after it. Runs joining the paragraph at the start come
// first and may hold a new line only as their last character, to end that
// paragraph; runs joining the one at the end come last, without a new line.
// An "old" run after body text joins the end: the paragraph it names goes on
// after the range. A joined style is read when the operation is applied, so
// text added to a checklist item ticked in the same edit takes its new state.
// A run in "body" is body text, and one in "todo" or "todo-done" a new
// checklist item, not ticked or ticked: each new paragraph in it gets a fresh
// style, with a fresh todo for an item, shared across runs until a new line
// ends it. A "todo" operation ticks or unticks the checklist item holding the
// character at `at`, through Notes' own ICTextController, and is applied
// before any text changes; `was` must be the item's state now. A "restyle"
// operation makes the paragraph at `at` a checklist item ("todo" or
// "todo-done") or body text ("body"), through the same controller's
// setTextStyle, as Notes' Format menu does; it is applied before the ticks
// and must change no character.
- (nullable NSDictionary *)applyToNote:(NSString *)uuid
                            operations:(NSArray<NSDictionary *> *)ops
                   expectingTextSHA256:(NSString *)sha
                      resultTextSHA256:(NSString *)resultSHA
                                 error:(NSError **)error {
    // Image attachments made for this edit: their media files are written at
    // once, so every way out without a save purges them.
    NSMutableArray *created = [NSMutableArray array];
    void (^abandon)(void) = ^{
        for (id a in created) CALL1(NSClassFromString(@"ICAttachment"), "purgeAttachment:", a);
        [created removeAllObjects];
        [self->_moc rollback];
    };
    @try {
        id note = [self noteWithUUID:uuid error:error];
        if (!note) return nil;
        // A copy: the storage's string is live, and this is the text as planned.
        NSString *text = [[CALL(note, "attributedString") string] copy] ?: @"";
        if (![NKSHA256(text) isEqualToString:sha.lowercaseString]) {
            abandon();
            FAIL(NKErrorPreconditionFailed,
                 @"the note's text is not the text the edit was planned against");
        }
        if (!ops.count) {
            abandon();
            FAIL(NKErrorExpectationFailed, @"nothing to apply");
        }
        NSString *fffc = @"\uFFFC";
        NSMutableArray<NSDictionary *> *plan = [NSMutableArray array];
        NSMutableArray<NSDictionary *> *todos = [NSMutableArray array];
        NSMutableArray<NSDictionary *> *restyles = [NSMutableArray array];
        // Each image put back or taken out, once: one attachment, one character.
        NSMutableSet<NSString *> *named = [NSMutableSet set];
        for (NSDictionary *op in ops) {
            NSString *kind = op[@"op"];
            NSNumber *atN = op[@"at"], *lenN = op[@"length"];
            if (![atN isKindOfClass:NSNumber.class] || ![lenN isKindOfClass:NSNumber.class]
                || atN.longLongValue < 0 || lenN.longLongValue < 0
                || (unsigned long long)(atN.longLongValue + lenN.longLongValue) > text.length) {
                abandon();
                FAIL(NKErrorExpectationFailed, @"an operation's range is outside the text");
            }
            NSRange range = NSMakeRange(atN.unsignedIntegerValue, lenN.unsignedIntegerValue);
            NSString *old = [text substringWithRange:range];
            BOOL detaching = [kind isEqualToString:@"replace"]
                && [op[@"detach"] isKindOfClass:NSArray.class] && [op[@"detach"] count];
            if ([old containsString:fffc] && !detaching) {
                abandon();
                FAIL(NKErrorExpectationFailed, @"an operation would touch an attachment at %lu",
                     (unsigned long)range.location);
            }
            NSMutableArray *toDetach = [NSMutableArray array];
            if (detaching) {
                // Each attachment character the range covers, named in order:
                // an image of this note, which Notes then marks for deletion.
                NSAttributedString *live = CALL(note, "attributedString");
                NSArray *names = op[@"detach"];
                NSUInteger k = 0;
                for (NSUInteger i = range.location; i < NSMaxRange(range); i++) {
                    if ([text characterAtIndex:i] != 0xFFFC) continue;
                    id tt = [live attribute:NSAttachmentAttributeName atIndex:i effectiveRange:NULL];
                    NSString *name = k < names.count ? names[k] : nil;
                    NSString *ident = tt ? CALL(tt, "attachmentIdentifier") : nil;
                    id att = ident ? CALL1(note, "attachmentWithIdentifier:", ident) : nil;
                    NSString *uti = att ? [att valueForKey:@"typeUTI"] : nil;
                    BOOL image = uti && ((BOOL (*)(id, SEL, id))objc_msgSend)(
                        NSClassFromString(@"ICAttachment"), NSSelectorFromString(@"typeUTIIsImage:"), uti);
                    if (![name isKindOfClass:NSString.class] || ![ident isEqual:name.uppercaseString]
                        || !att || !image || [named containsObject:ident]
                        || ![att isKindOfClass:NSClassFromString(@"ICAttachment")]) {
                        abandon();
                        FAIL(NKErrorExpectationFailed,
                             @"the attachment at %lu is not the image planned; only an image "
                             @"is taken out natively", (unsigned long)i);
                    }
                    [toDetach addObject:att];
                    [named addObject:ident];
                    k++;
                }
                if (k != names.count) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"the attachments at %lu are not the ones planned",
                         (unsigned long)range.location);
                }
            }
            if ([kind isEqualToString:@"replace"]) {
                if (![op[@"old"] isKindOfClass:NSString.class] || ![old isEqualToString:op[@"old"]]) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"the text at %lu is not the text planned",
                         (unsigned long)range.location);
                }
                NSArray *runs = op[@"runs"];
                if (![runs isKindOfClass:NSArray.class] || (!runs.count && !range.length)) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"a replace at %lu changes nothing",
                         (unsigned long)range.location);
                }
                NSAttributedString *original = CALL(note, "attributedString");
                id (^styleAt)(NSUInteger) = ^id(NSUInteger i) {
                    return i < original.length
                        ? [original attribute:@"TTStyle" atIndex:i effectiveRange:NULL] : nil;
                };
                id before = range.location > 0 ? styleAt(range.location - 1) : nil;
                id old = range.length ? styleAt(range.location) : nil;
                id after = styleAt(NSMaxRange(range));
                Class P = NSClassFromString(@"ICTTParagraphStyle");
                id body = nil;
                NSString *bodyMode = nil;
                NSMutableArray *segments = [NSMutableArray array];
                // 0 joining the paragraph at the start, 1 body, 2 joining the end.
                int phase = 0;
                BOOL ended = NO;
                for (NSDictionary *run in runs) {
                    NSString *t = run[@"text"];
                    id imagePath = run[@"image"], reattach = run[@"attachment"];
                    BOOL object = imagePath || reattach;
                    if (![t isKindOfClass:NSString.class] || !t.length
                        || (object ? ![t isEqualToString:fffc] || (imagePath && reattach)
                                   : [t containsString:fffc])) {
                        abandon();
                        FAIL(NKErrorExpectationFailed,
                             @"a run must be text without U+FFFC, or one U+FFFC with an image");
                    }
                    if (imagePath) {
                        // A new image: a file Notes takes as an image.
                        NSURL *file = [imagePath isKindOfClass:NSString.class]
                            ? [NSURL fileURLWithPath:imagePath] : nil;
                        NSString *uti = nil;
                        UTType *type = nil;
                        [file getResourceValue:&type forKey:NSURLContentTypeKey error:NULL];
                        uti = type.identifier;
                        BOOL isDir = NO;
                        // What the bytes are, not only what the name says.
                        NSString *sniffed = nil;
                        size_t frames = 0;
                        CGImageSourceRef source = file
                            ? CGImageSourceCreateWithURL((__bridge CFURLRef)file, NULL) : NULL;
                        if (source) {
                            CFStringRef kind = CGImageSourceGetType(source);
                            sniffed = kind ? [(__bridge NSString *)kind copy] : nil;
                            frames = CGImageSourceGetCount(source);
                            CFRelease(source);
                        }
                        if (!file || ![NSFileManager.defaultManager fileExistsAtPath:file.path isDirectory:&isDir]
                            || isDir || !uti || !sniffed || !frames
                            || !((BOOL (*)(id, SEL, id))objc_msgSend)(NSClassFromString(@"ICAttachment"),
                                    NSSelectorFromString(@"typeUTIIsImage:"), sniffed)
                            || !((BOOL (*)(id, SEL, id))objc_msgSend)(
                                NSClassFromString(@"ICAttachment"), NSSelectorFromString(@"typeUTIIsImage:"), uti)) {
                            abandon();
                            FAIL(NKErrorExpectationFailed, @"not an image file Notes takes: %@", imagePath);
                        }
                    } else if (reattach) {
                        // An image this edit's undo puts back: one of this note's
                        // own, which the edit took out, so marked for deletion.
                        id att = [reattach isKindOfClass:NSString.class]
                            ? CALL1(note, "attachmentWithIdentifier:", [reattach uppercaseString]) : nil;
                        NSString *uti = att ? [att valueForKey:@"typeUTI"] : nil;
                        if (!att || ![[att valueForKey:@"markedForDeletion"] boolValue] || !uti
                            || [named containsObject:[reattach uppercaseString]]
                            || !((BOOL (*)(id, SEL, id))objc_msgSend)(NSClassFromString(@"ICAttachment"),
                                    NSSelectorFromString(@"typeUTIIsImage:"), uti)) {
                            abandon();
                            FAIL(NKErrorExpectationFailed,
                                 @"%@ is not an image of this note that was taken out, named once",
                                 reattach);
                        }
                        [named addObject:[reattach uppercaseString]];
                    }
                    NSString *mode = run[@"style"] ?: @"body";
                    BOOL fresh = [mode isEqual:@"body"] || [mode isEqual:@"todo"]
                        || [mode isEqual:@"todo-done"];
                    if (!fresh && ![mode isEqual:@"before"] && ![mode isEqual:@"old"]
                        && ![mode isEqual:@"after"]) {
                        abandon();
                        FAIL(NKErrorExpectationFailed, @"unknown run style %@", mode);
                    }
                    id joined = [mode isEqual:@"before"] ? before : [mode isEqual:@"old"] ? old
                        : [mode isEqual:@"after"] ? after : nil;
                    BOOL joins = !fresh;
                    // "old" names the paragraph whose first character is
                    // replaced: at the start when nothing comes before it,
                    // otherwise the paragraph that continues after the range.
                    int want = [mode isEqual:@"after"] ? 2
                        : [mode isEqual:@"old"] ? (phase == 0 ? 0 : 2) : joins ? 0 : 1;
                    NSRange nl = [t rangeOfString:@"\n"];
                    if (joins && (!joined || want < phase || (want == 0 && ended)
                                  || (nl.location != NSNotFound
                                      && (want == 2 || NSMaxRange(nl) != t.length)))) {
                        abandon();
                        FAIL(NKErrorExpectationFailed,
                             @"a run joining a paragraph (%@) is out of place at %lu",
                             mode, (unsigned long)range.location);
                    }
                    if (!joins && phase == 2) {
                        abandon();
                        FAIL(NKErrorExpectationFailed, @"body text after a run joining the end");
                    }
                    phase = want;
                    if (want == 0 && nl.location != NSNotFound) ended = YES;
                    NSMutableDictionary *attrs = [NSMutableDictionary dictionary];
                    id link = run[@"link"];
                    if (link && link != NSNull.null) {
                        NSURL *url = [link isKindOfClass:NSString.class] ? [NSURL URLWithString:link] : nil;
                        if (!url.scheme.length) {
                            abandon();
                            FAIL(NKErrorExpectationFailed, @"not a URL: %@", link);
                        }
                        attrs[NSLinkAttributeName] = url;
                    }
                    // Split at each new line, which ends its paragraph.
                    NSUInteger from = 0;
                    while (from < t.length) {
                        NSRange nl = [t rangeOfString:@"\n" options:0
                                                range:NSMakeRange(from, t.length - from)];
                        NSUInteger to = nl.location == NSNotFound ? t.length : NSMaxRange(nl);
                        NSMutableDictionary *segment = [@{
                            @"text": [t substringWithRange:NSMakeRange(from, to - from)],
                            @"attrs": [attrs copy]} mutableCopy];
                        if (imagePath) segment[@"image"] = imagePath;
                        if (reattach) segment[@"attachment"] = [reattach uppercaseString];
                        if (joins) {
                            // Which character's paragraph, read when applied.
                            segment[@"join"] = @([mode isEqual:@"before"] ? range.location - 1
                                : [mode isEqual:@"old"] ? range.location : NSMaxRange(range));
                        } else {
                            if (!body || ![bodyMode isEqual:mode]) {
                                BOOL item = ![mode isEqual:@"body"];
                                body = ((id (*)(id, SEL, unsigned))objc_msgSend)(
                                    P, NSSelectorFromString(@"paragraphStyleNamed:"),
                                    item ? kChecklistStyle : kBodyStyle);
                                if (item && [mode isEqual:@"todo-done"]) {
                                    id todo = ((id (*)(id, SEL, BOOL))objc_msgSend)(
                                        CALL(body, "todo"), NSSelectorFromString(@"todoWithDone:"), YES);
                                    CALL1(body, "setTodo:", todo);
                                }
                                if (item && !CALL(body, "todo")) {
                                    abandon();
                                    FAIL(NKErrorManifestMismatch, @"a new checklist style has no todo");
                                }
                                bodyMode = mode;
                            }
                            segment[@"style"] = body;
                        }
                        [segments addObject:segment];
                        if (nl.location != NSNotFound && !joins) body = nil;
                        from = to;
                    }
                }
                [plan addObject:@{@"op": kind, @"range": [NSValue valueWithRange:range],
                                  @"segments": segments, @"detach": toDetach}];
            } else if ([kind isEqualToString:@"link"]) {
                if (!range.length) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"a link needs a range");
                }
                id link = op[@"url"];
                NSURL *url = [link isKindOfClass:NSString.class] ? [NSURL URLWithString:link] : nil;
                if (link && link != NSNull.null && !url.scheme.length) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"not a URL: %@", link);
                }
                [plan addObject:@{@"op": kind, @"range": [NSValue valueWithRange:range],
                                  @"url": url ?: NSNull.null}];
            } else if ([kind isEqualToString:@"todo"]) {
                if (range.length || range.location >= text.length
                    || ![op[@"done"] isKindOfClass:NSNumber.class]
                    || ![op[@"was"] isKindOfClass:NSNumber.class]) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"a todo operation names one character, done and was");
                }
                id style = [CALL(note, "attributedString") attribute:@"TTStyle"
                                                            atIndex:range.location effectiveRange:NULL];
                id todo = style ? CALL(style, "todo") : nil;
                if (!todo || !((BOOL (*)(id, SEL))objc_msgSend)(style, NSSelectorFromString(@"isChecklist"))) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"the paragraph at %lu is not a checklist item",
                         (unsigned long)range.location);
                }
                BOOL done = ((BOOL (*)(id, SEL))objc_msgSend)(todo, NSSelectorFromString(@"done"));
                if (done != [op[@"was"] boolValue]) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"the checklist item at %lu is not in the state planned",
                         (unsigned long)range.location);
                }
                NSRange paragraph = [text paragraphRangeForRange:range];
                for (NSDictionary *t in [todos arrayByAddingObjectsFromArray:restyles]) {
                    if (NSEqualRanges([t[@"range"] rangeValue], paragraph)) {
                        abandon();
                        FAIL(NKErrorExpectationFailed, @"two todo operations on one item at %lu",
                             (unsigned long)range.location);
                    }
                }
                [todos addObject:@{@"range": [NSValue valueWithRange:paragraph], @"done": op[@"done"]}];
            } else if ([kind isEqualToString:@"restyle"]) {
                NSString *to = op[@"style"];
                BOOL toItem = [to isEqual:@"todo"] || [to isEqual:@"todo-done"];
                if (range.length || range.location > text.length
                    || !(toItem || [to isEqual:@"body"])) {
                    abandon();
                    FAIL(NKErrorExpectationFailed,
                         @"a restyle operation names one paragraph and body, todo or todo-done");
                }
                NSRange paragraph = [text paragraphRangeForRange:range];
                id style = range.location < text.length
                    ? [CALL(note, "attributedString") attribute:@"TTStyle" atIndex:range.location
                                                  effectiveRange:NULL] : nil;
                BOOL isItem = style && ((BOOL (*)(id, SEL))objc_msgSend)(
                    style, NSSelectorFromString(@"isChecklist"));
                if (isItem == toItem || paragraph.location != range.location) {
                    abandon();
                    FAIL(NKErrorExpectationFailed, @"the paragraph at %lu is not as planned",
                         (unsigned long)range.location);
                }
                // Only body text becomes an item: back again it is body text,
                // so a heading or a list line would not survive the undo.
                unsigned kindNow = style ? ((unsigned (*)(id, SEL))objc_msgSend)(
                    style, NSSelectorFromString(@"style")) : kBodyStyle;
                if (toItem && kindNow != kBodyStyle) {
                    abandon();
                    FAIL(NKErrorExpectationFailed,
                         @"the line at %lu is not body text (style %u), and only body text "
                         @"becomes a checklist item natively", (unsigned long)range.location, kindNow);
                }
                for (NSDictionary *t in [todos arrayByAddingObjectsFromArray:restyles]) {
                    if (NSEqualRanges([t[@"range"] rangeValue], paragraph)) {
                        abandon();
                        FAIL(NKErrorExpectationFailed, @"two operations on one paragraph's style at %lu",
                             (unsigned long)range.location);
                    }
                }
                [restyles addObject:@{@"range": [NSValue valueWithRange:paragraph], @"style": to}];
            } else {
                abandon();
                FAIL(NKErrorExpectationFailed, @"unknown operation %@", kind);
            }
        }
        // By place, an insertion before anything else that starts there, so
        // that, applied last first, it goes in after a link set on the text
        // that follows it.
        [plan sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
            NSRange x = [a[@"range"] rangeValue], y = [b[@"range"] rangeValue];
            if (x.location != y.location) return x.location < y.location ? NSOrderedAscending : NSOrderedDescending;
            if (!x.length != !y.length) return !x.length ? NSOrderedAscending : NSOrderedDescending;
            return NSOrderedSame;
        }];
        for (NSUInteger i = 1; i < plan.count; i++) {
            NSRange a = [plan[i - 1][@"range"] rangeValue], b = [plan[i][@"range"] rangeValue];
            if (NSMaxRange(a) > b.location || (a.location == b.location && !a.length && !b.length)) {
                abandon();
                FAIL(NKErrorExpectationFailed, @"two operations overlap at %lu", (unsigned long)b.location);
            }
        }
        NSString *writer = [CALL(CALL(note, "mergeableString"), "replicaUUID") UUIDString];
        if (![writer isEqualToString:_replica.UUIDString]) {
            abandon();
            FAIL(NKErrorReplicaMismatch, @"the edit would be written as %@", writer);
        }
        // Images last, once everything else is known to be in order: a new
        // one's media file is written now, and must land inside the store's
        // own folder; one put back is undeleted, as Notes undoes a delete.
        NSUInteger images = 0;
        for (NSDictionary *p in plan) {
            for (NSMutableDictionary *segment in p[@"segments"]) {
                id att = nil;
                if (segment[@"image"]) {
                    att = CALL1(note, "addAttachmentWithFileURL:",
                                [NSURL fileURLWithPath:segment[@"image"]]);
                    if (att) [created addObject:att];
                    NSURL *media = att ? CALL([att valueForKey:@"media"], "mediaURL") : nil;
                    if (!att || !media || ![NKResolved(media) hasPrefix:_root]) {
                        abandon();
                        FAIL(NKErrorStoreRefused, @"the image's file would not be kept in %@", _root);
                    }
                } else if (segment[@"attachment"]) {
                    att = CALL1(note, "attachmentWithIdentifier:", segment[@"attachment"]);
                    CALL1(NSClassFromString(@"ICAttachment"), "undeleteAttachment:", att);
                    if ([[att valueForKey:@"markedForDeletion"] boolValue]) {
                        abandon();
                        FAIL(NKErrorExpectationFailed, @"Notes did not put back %@", segment[@"attachment"]);
                    }
                }
                if (!att) continue;
                id tt = [NSClassFromString(@"ICTTAttachment") new];
                CALL1(tt, "setAttachmentIdentifier:", [att valueForKey:@"identifier"]);
                CALL1(tt, "setAttachmentUTI:", [att valueForKey:@"typeUTI"]);
                NSMutableDictionary *attrs = [segment[@"attrs"] mutableCopy];
                attrs[NSAttachmentAttributeName] = tt;
                segment[@"attrs"] = attrs;
                images++;
            }
        }

        id storage = CALL(note, "textStorage");
        id styler = [NSClassFromString(@"ICTextController") new];
        CALL1(storage, "setStyler:", styler);
        __block NSString *failed = nil;
        ((void (*)(id, SEL, unsigned long long, void (^)(void)))objc_msgSend)(storage,
            NSSelectorFromString(@"editWithAttributeOptions:usingBlock:"), 0, ^{
                // Restyles first, then ticks, on the text as planned; neither
                // may change a character.
                for (NSDictionary *t in restyles) {
                    NSRange r = [t[@"range"] rangeValue];
                    NSString *to = t[@"style"];
                    BOOL toItem = ![to isEqual:@"body"];
                    NSUInteger before = [(NSAttributedString *)storage length];
                    // Without the paragraph's new line: a range that reaches the
                    // next paragraph's start restyles that one's identity too.
                    NSRange inner = r;
                    if (inner.length && [[(NSAttributedString *)storage string]
                            characterAtIndex:NSMaxRange(inner) - 1] == '\n') inner.length--;
                    ((long long (*)(id, SEL, unsigned int, NSRange, id))objc_msgSend)(styler,
                        NSSelectorFromString(@"setTextStyle:range:inTextStorage:"),
                        toItem ? kChecklistStyle : kBodyStyle, inner, storage);
                    if ([(NSAttributedString *)storage length] != before) {
                        if (!failed) failed = [NSString stringWithFormat:
                            @"Notes changed the text when restyling the paragraph at %lu",
                            (unsigned long)r.location];
                        continue;
                    }
                    id now = r.location < before
                        ? [(NSAttributedString *)storage attribute:@"TTStyle" atIndex:r.location
                                                     effectiveRange:NULL] : nil;
                    BOOL isItem = now && ((BOOL (*)(id, SEL))objc_msgSend)(
                        now, NSSelectorFromString(@"isChecklist"));
                    if (isItem != toItem && !failed) failed = [NSString stringWithFormat:
                        @"Notes did not restyle the paragraph at %lu", (unsigned long)r.location];
                    if (toItem && isItem && [to isEqual:@"todo-done"]) {
                        BOOL ok = ((BOOL (*)(id, SEL, BOOL, NSRange, id))objc_msgSend)(styler,
                            NSSelectorFromString(@"setDone:range:inTextStorage:"), YES, r, storage);
                        if (!ok && !failed) failed = [NSString stringWithFormat:
                            @"Notes did not tick the checklist item at %lu", (unsigned long)r.location];
                    }
                }
                for (NSDictionary *t in todos) {
                    NSRange r = [t[@"range"] rangeValue];
                    BOOL ok = ((BOOL (*)(id, SEL, BOOL, NSRange, id))objc_msgSend)(styler,
                        NSSelectorFromString(@"setDone:range:inTextStorage:"),
                        [t[@"done"] boolValue], r, storage);
                    id now = CALL([(NSAttributedString *)storage attribute:@"TTStyle"
                                                                    atIndex:r.location
                                                             effectiveRange:NULL], "todo");
                    if (!ok && !failed) failed = [NSString stringWithFormat:
                        @"Notes did not tick the checklist item at %lu", (unsigned long)r.location];
                    if (now && ((BOOL (*)(id, SEL))objc_msgSend)(now, NSSelectorFromString(@"done"))
                            != [t[@"done"] boolValue] && !failed)
                        failed = [NSString stringWithFormat:
                            @"the checklist item at %lu is not in the state asked", (unsigned long)r.location];
                }
                for (NSInteger i = (NSInteger)plan.count - 1; i >= 0; i--) {
                    NSDictionary *p = plan[i];
                    NSRange r = [p[@"range"] rangeValue];
                    if ([p[@"op"] isEqualToString:@"replace"]) {
                        NSMutableAttributedString *with = [NSMutableAttributedString new];
                        NSAttributedString *live = storage;
                        for (NSDictionary *segment in p[@"segments"]) {
                            NSMutableDictionary *attrs = [segment[@"attrs"] mutableCopy];
                            id style = segment[@"style"];
                            if (!style) {
                                NSUInteger at = [segment[@"join"] unsignedIntegerValue];
                                style = at < live.length
                                    ? [live attribute:@"TTStyle" atIndex:at effectiveRange:NULL] : nil;
                            }
                            if (!style && !failed) failed = @"a joined paragraph has no style";
                            if (style) attrs[@"TTStyle"] = style;
                            [with appendAttributedString:[[NSAttributedString alloc]
                                initWithString:segment[@"text"] attributes:attrs]];
                        }
                        [(NSMutableAttributedString *)storage replaceCharactersInRange:r
                                                                  withAttributedString:with];
                    } else if (p[@"url"] == NSNull.null) {
                        [(NSMutableAttributedString *)storage removeAttribute:NSLinkAttributeName range:r];
                    } else {
                        [(NSMutableAttributedString *)storage addAttribute:NSLinkAttributeName
                                                                     value:p[@"url"] range:r];
                    }
                }
            });
        CALL(storage, "fixupAfterEditing");
        CALL1(storage, "setStyler:", nil);
        if (failed) {
            abandon();
            FAIL(NKErrorExpectationFailed, @"%@; nothing was saved", failed);
        }
        // An image taken out is marked for deletion, as Notes does, and kept
        // until Notes syncs it: so the undo can put the same one back.
        NSUInteger detached = 0;
        for (NSDictionary *p in plan) {
            for (id att in p[@"detach"] ?: @[]) {
                CALL1(NSClassFromString(@"ICAttachment"), "deleteAttachment:", att);
                detached++;
            }
        }
        CALL(note, "updateModificationDateAndChangeCount");

        NSString *after = [CALL(note, "attributedString") string] ?: @"";
        if (![NKSHA256(after) isEqualToString:resultSHA.lowercaseString]) {
            abandon();
            FAIL(NKErrorExpectationFailed,
                 @"the edited text is not the text planned (%lu units, from %lu); nothing was saved",
                 (unsigned long)after.length, (unsigned long)text.length);
        }
        if (!NSThread.isMainThread) {
            abandon();
            FAIL(NKErrorSaveFailed, @"the save would not run on the main thread");
        }
        NSError *saveError = nil;
        if (![_moc save:&saveError]) {
            abandon();
            FAIL(NKErrorSaveFailed, @"%@", saveError.localizedDescription ?: @"save failed");
        }
        NSMutableDictionary *out = [[self stateOf:note] mutableCopy];
        out[@"applied"] = @(plan.count + todos.count + restyles.count);
        out[@"images_added"] = @(images);
        out[@"images_removed"] = @(detached);
        [created removeAllObjects];
        out[@"replica"] = [CALL(CALL(note, "mergeableString"), "replicaUUID") UUIDString] ?: @"";
        return out;
    } @catch (NSException *e) {
        abandon();
        FAIL(NKErrorException, @"%@: %@. Nothing was saved.", e.name, e.reason);
    }
}

// A new note: Notes' own factory, then the text through the same recipe as
// apply, in one save. Every run takes a fresh style per paragraph, shared
// across runs until a new line ends it: "title", "body", "todo" (a new
// checklist item) or "todo-done" (a ticked one).
- (nullable NSDictionary *)createNoteInFolder:(NSString *)folderID
                                         runs:(NSArray<NSDictionary *> *)runs
                             resultTextSHA256:(NSString *)resultSHA
                                        error:(NSError **)error {
    @try {
        id folder = ((id (*)(id, SEL, id, id))objc_msgSend)(NSClassFromString(@"ICFolder"),
            NSSelectorFromString(@"folderWithIdentifier:context:"), folderID, _moc);
        if (!folder) FAIL(NKErrorNoteNotFound, @"no folder %@", folderID);
        BOOL (^is)(NSString *) = ^BOOL(NSString *sel) {
            return ((BOOL (*)(id, SEL))objc_msgSend)(folder, NSSelectorFromString(sel));
        };
        if (is(@"isTrashFolder") || is(@"isSmartFolder") || is(@"isSharedViaICloud")
            || [[folder valueForKey:@"markedForDeletion"] boolValue]) {
            [_moc rollback];
            FAIL(NKErrorNoteRefused, @"the folder is the trash, smart, shared or being deleted");
        }
        if (!runs.count) {
            [_moc rollback];
            FAIL(NKErrorExpectationFailed, @"a new note needs text");
        }
        NSString *fffc = @"\uFFFC";
        Class P = NSClassFromString(@"ICTTParagraphStyle");
        NSMutableAttributedString *with = [NSMutableAttributedString new];
        id style = nil;
        NSString *styleMode = nil;
        for (NSDictionary *run in runs) {
            NSString *t = run[@"text"];
            NSString *mode = run[@"style"] ?: @"body";
            if (![t isKindOfClass:NSString.class] || !t.length || [t containsString:fffc]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"a run must be text, without U+FFFC");
            }
            unsigned named = [mode isEqual:@"title"] ? kTitleStyle : [mode isEqual:@"body"] ? kBodyStyle
                : ([mode isEqual:@"todo"] || [mode isEqual:@"todo-done"]) ? kChecklistStyle : UINT_MAX;
            if (named == UINT_MAX) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"unknown run style %@ for a new note", mode);
            }
            NSMutableDictionary *attrs = [NSMutableDictionary dictionary];
            id link = run[@"link"];
            if (link && link != NSNull.null) {
                NSURL *url = [link isKindOfClass:NSString.class] ? [NSURL URLWithString:link] : nil;
                if (!url.scheme.length) {
                    [_moc rollback];
                    FAIL(NKErrorExpectationFailed, @"not a URL: %@", link);
                }
                attrs[NSLinkAttributeName] = url;
            }
            NSUInteger from = 0;
            while (from < t.length) {
                NSRange nl = [t rangeOfString:@"\n" options:0 range:NSMakeRange(from, t.length - from)];
                NSUInteger to = nl.location == NSNotFound ? t.length : NSMaxRange(nl);
                if (!style || ![styleMode isEqual:mode]) {
                    style = ((id (*)(id, SEL, unsigned))objc_msgSend)(
                        P, NSSelectorFromString(@"paragraphStyleNamed:"), named);
                    if ([mode isEqual:@"todo-done"]) {
                        CALL1(style, "setTodo:", ((id (*)(id, SEL, BOOL))objc_msgSend)(
                            CALL(style, "todo"), NSSelectorFromString(@"todoWithDone:"), YES));
                    }
                    styleMode = mode;
                }
                attrs[@"TTStyle"] = style;
                [with appendAttributedString:[[NSAttributedString alloc]
                    initWithString:[t substringWithRange:NSMakeRange(from, to - from)] attributes:attrs]];
                if (nl.location != NSNotFound) style = nil;
                from = to;
            }
        }

        id note = ((id (*)(id, SEL, id))objc_msgSend)(NSClassFromString(@"ICNote"),
            NSSelectorFromString(@"newEmptyNoteInFolder:"), folder);
        if (!note) {
            [_moc rollback];
            FAIL(NKErrorSaveFailed, @"Notes made no note");
        }
        // Before anything reads the mergeable string or the text storage.
        CALL1(note, "setCurrentReplicaID:", _replica);
        // A new note's document is made with a replica of its own, whatever
        // the note's current one. Empty, it holds nothing written under
        // that replica yet, so taking notekit's is the same as being made
        // with it; the saved document's replica table is checked after.
        id mergeable = CALL(note, "mergeableString");
        if (![CALL(mergeable, "replicaUUID") isEqual:_replica]) {
            if ([[CALL(note, "attributedString") string] length]) {
                [_moc rollback];
                FAIL(NKErrorReplicaMismatch, @"the new note's document is not empty");
            }
            CALL1(mergeable, "setReplicaUUID:", _replica);
        }
        id storage = CALL(note, "textStorage");
        id styler = [NSClassFromString(@"ICTextController") new];
        CALL1(storage, "setStyler:", styler);
        ((void (*)(id, SEL, unsigned long long, void (^)(void)))objc_msgSend)(storage,
            NSSelectorFromString(@"editWithAttributeOptions:usingBlock:"), 0, ^{
                [(NSMutableAttributedString *)storage replaceCharactersInRange:
                    NSMakeRange(0, [(NSAttributedString *)storage length]) withAttributedString:with];
            });
        CALL(storage, "fixupAfterEditing");
        CALL1(storage, "setStyler:", nil);
        CALL(note, "updateModificationDateAndChangeCount");

        NSString *after = [[CALL(note, "attributedString") string] copy] ?: @"";
        if (![NKSHA256(after) isEqualToString:resultSHA.lowercaseString]) {
            [_moc rollback];
            FAIL(NKErrorExpectationFailed,
                 @"the new note's text is not the text planned (%lu units); nothing was saved",
                 (unsigned long)after.length);
        }
        NSString *writer = [CALL(CALL(note, "mergeableString"), "replicaUUID") UUIDString];
        if (![writer isEqualToString:_replica.UUIDString]) {
            [_moc rollback];
            FAIL(NKErrorReplicaMismatch, @"the note would be written as %@", writer);
        }
        if (!NSThread.isMainThread) {
            [_moc rollback];
            FAIL(NKErrorSaveFailed, @"the save would not run on the main thread");
        }
        NSError *saveError = nil;
        if (![_moc save:&saveError]) {
            [_moc rollback];
            FAIL(NKErrorSaveFailed, @"%@", saveError.localizedDescription ?: @"save failed");
        }
        NSMutableDictionary *out = [[self stateOf:note] mutableCopy];
        out[@"identifier"] = [note valueForKey:@"identifier"] ?: @"";
        out[@"replica"] = writer ?: @"";
        return out;
    } @catch (NSException *e) {
        [_moc rollback];
        FAIL(NKErrorException, @"%@: %@. Nothing was saved.", e.name, e.reason);
    }
}

// Notes marks a new tag for deletion when it saves a note it last loaded
// before notekit wrote the tag in. The tag stays in the
// note; only its ICHashtag record is marked. This takes the mark off, for a tag
// the note itself holds, and changes nothing else.
- (nullable NSDictionary *)reviveTags:(NSArray<NSString *> *)names
                               ofNote:(NSString *)uuid
                                error:(NSError **)error {
    @try {
        id note = [self noteWithUUID:uuid error:error];
        if (!note) return nil;
        NSManagedObjectModel *model = _moc.persistentStoreCoordinator.managedObjectModel;
        NSEntityDescription *tagEntity = model.entitiesByName[@"ICHashtag"];
        NSEntityDescription *inlineEntity = model.entitiesByName[@"ICInlineAttachment"];
        if (!tagEntity.attributesByName[@"standardizedContent"]
            || !tagEntity.attributesByName[@"markedForDeletion"]
            || !inlineEntity.attributesByName[@"tokenContentIdentifier"]
            || !inlineEntity.attributesByName[@"markedForDeletion"]
            || !inlineEntity.relationshipsByName[@"note"]) {
            [_moc rollback];
            FAIL(NKErrorManifestMismatch, @"ICHashtag or ICInlineAttachment lacks an attribute this needs");
        }
        if (!names.count) {
            [_moc rollback];
            FAIL(NKErrorExpectationFailed, @"no tags to revive");
        }

        // Validate everything, then change.
        NSCharacterSet *space = NSCharacterSet.whitespaceAndNewlineCharacterSet;
        NSMutableArray<NSDictionary *> *plan = [NSMutableArray array];
        NSMutableArray<NSString *> *already = [NSMutableArray array];
        NSMutableSet<NSString *> *seen = [NSMutableSet set];
        for (NSString *name in names) {
            if (![name isKindOfClass:NSString.class] || name.length < 2 || ![name hasPrefix:@"#"]
                || [name rangeOfCharacterFromSet:space].location != NSNotFound) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"not a tag name: %@", name);
            }
            NSString *std = [name substringFromIndex:1];
            if ([seen containsObject:std.uppercaseString]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"%@ is named twice", name);
            }
            [seen addObject:std.uppercaseString];
            NSError *fetchError = nil;
            NSFetchRequest *fr = [NSFetchRequest fetchRequestWithEntityName:@"ICHashtag"];
            fr.predicate = [NSPredicate predicateWithFormat:@"standardizedContent ==[c] %@", std];
            NSArray *found = [_moc executeFetchRequest:fr error:&fetchError];
            if (found.count != 1) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"%lu tag records are %@, not one",
                     (unsigned long)found.count, name);
            }
            NSFetchRequest *uses = [NSFetchRequest fetchRequestWithEntityName:@"ICInlineAttachment"];
            uses.predicate = [NSPredicate predicateWithFormat:
                @"note == %@ AND tokenContentIdentifier ==[c] %@ AND markedForDeletion == NO", note, std];
            NSUInteger count = [_moc countForFetchRequest:uses error:&fetchError];
            if (count == 0 || count == NSNotFound) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"the note holds no live %@ tag", name);
            }
            id tag = found.firstObject;
            if ([[tag valueForKey:@"markedForDeletion"] boolValue]) {
                [plan addObject:@{@"name": name, @"tag": tag}];
            } else {
                [already addObject:name];
            }
        }

        NSMutableArray<NSString *> *revived = [NSMutableArray array];
        NSMutableDictionary<NSString *, NSArray *> *changed = [NSMutableDictionary dictionary];
        for (NSDictionary *p in plan) {
            id tag = p[@"tag"];
            CALL(tag, "unmarkForDeletion");
            if ([[tag valueForKey:@"markedForDeletion"] boolValue]) {
                [_moc rollback];
                FAIL(NKErrorExpectationFailed, @"%@ is still marked after unmarkForDeletion", p[@"name"]);
            }
            [revived addObject:p[@"name"]];
        }
        // Nothing but the tags being revived, and their cloud state, may change.
        NSSet *planned = [NSSet setWithArray:[plan valueForKey:@"tag"]];
        NSMutableSet *allowed = [planned mutableCopy];
        for (id tag in planned) {
            id state = [tag valueForKey:@"cloudState"];
            if (state) [allowed addObject:state];
        }
        for (NSManagedObject *o in _moc.updatedObjects) {
            changed[[NSString stringWithFormat:@"%@ %@", o.entity.name,
                     o.objectID.URIRepresentation.lastPathComponent]] =
                [o.changedValues.allKeys sortedArrayUsingSelector:@selector(compare:)];
        }
        // Measured on a copy: the tag's mark, and its cloud
        // state's local version and its date, which queue it for upload.
        NSSet *tagKeys = [NSSet setWithObject:@"markedForDeletion"];
        NSSet *stateKeys = [NSSet setWithArray:@[@"currentLocalVersion", @"localVersionDate"]];
        BOOL wider = NO;
        for (NSManagedObject *o in _moc.updatedObjects) {
            NSSet *keys = [NSSet setWithArray:o.changedValues.allKeys];
            if (![keys isSubsetOfSet:[planned containsObject:o] ? tagKeys : stateKeys]) wider = YES;
        }
        if (wider || _moc.insertedObjects.count || _moc.deletedObjects.count
            || ![_moc.updatedObjects isSubsetOfSet:allowed]) {
            [_moc rollback];
            FAIL(NKErrorExpectationFailed, @"reviving would change more than the tags: %@, "
                 @"%lu inserted, %lu deleted", changed,
                 (unsigned long)_moc.insertedObjects.count, (unsigned long)_moc.deletedObjects.count);
        }
        if (plan.count) {
            if (!NSThread.isMainThread) {
                [_moc rollback];
                FAIL(NKErrorSaveFailed, @"the save would not run on the main thread");
            }
            NSError *saveError = nil;
            if (![_moc save:&saveError]) {
                [_moc rollback];
                FAIL(NKErrorSaveFailed, @"%@", saveError.localizedDescription ?: @"save failed");
            }
        }
        return @{@"revived": revived, @"already": already, @"changed": changed};
    } @catch (NSException *e) {
        [_moc rollback];
        FAIL(NKErrorException, @"%@: %@. Nothing was saved.", e.name, e.reason);
    }
}

@end
