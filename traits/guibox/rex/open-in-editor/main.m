// macOS hands an app the files to open in an Apple event, which a shell script
// can't receive. This receives them and passes their paths to the open-files
// script in the bundle's Resources.
#import <Cocoa/Cocoa.h>

@interface Opener : NSObject <NSApplicationDelegate>
@end

@implementation Opener

- (void)application:(NSApplication *)application openURLs:(NSArray<NSURL *> *)urls {
  NSMutableArray<NSString *> *paths = [NSMutableArray array];
  for (NSURL *url in urls) {
    if (url.isFileURL) [paths addObject:url.path];
  }
  if (paths.count > 0) [self open:paths];
  [NSApp terminate:nil];
}

- (void)open:(NSArray<NSString *> *)paths {
  NSTask *task = [[NSTask alloc] init];
  NSPipe *errors = [NSPipe pipe];
  task.executableURL = [[NSBundle mainBundle] URLForResource:@"open-files" withExtension:nil];
  task.arguments = paths;
  task.standardError = errors;

  NSError *error = nil;
  NSString *reason = nil;
  if (![task launchAndReturnError:&error]) {
    reason = error.localizedDescription;
  } else {
    NSData *output = [errors.fileHandleForReading readDataToEndOfFile];
    [task waitUntilExit];
    if (task.terminationStatus != 0) {
      reason = [[NSString alloc] initWithData:output encoding:NSUTF8StringEncoding];
    }
  }
  if (reason == nil) return;

  NSAlert *alert = [[NSAlert alloc] init];
  alert.messageText = @"Could not open the file in the editor";
  alert.informativeText = reason;
  [NSApp activateIgnoringOtherApps:YES];
  [alert runModal];
}

// Opened with no file, there is nothing to do. The delay leaves time for the
// open event, which can arrive just after launch.
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
    [NSApp terminate:nil];
  });
}

@end

int main(void) {
  @autoreleasepool {
    NSApplication *app = [NSApplication sharedApplication];
    Opener *opener = [[Opener alloc] init];
    app.delegate = opener;
    [app run];
  }
  return 0;
}
