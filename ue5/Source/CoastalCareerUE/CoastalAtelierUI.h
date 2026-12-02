#pragma once

#include "CoreMinimal.h"
#include "Templates/SharedPointer.h"

class ACareerBridgeGameMode;
class SWidget;

/** 创建 1:1 落日工坊中文驾驶 HUD（驾驶与倒计时态显示）。 */
TSharedRef<SWidget> CreateCoastalAtelierHud(ACareerBridgeGameMode* GameMode);

/** 创建全站 6 站落日工坊界面覆盖层（主页 / 生涯赛事板 / 赛前简报 / 车库改装 / 多层级设置 / 暂停 / 结算）。 */
TSharedRef<SWidget> CreateCoastalAtelierScreens(ACareerBridgeGameMode* GameMode);

/** 创建启动期间独占视口的着色器进度遮罩。 */
TSharedRef<SWidget> CreateCoastalShaderPrewarm(ACareerBridgeGameMode* GameMode);
