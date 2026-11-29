#pragma once
#include <cstdint>
// Genshin Impact 7.0 offsets (public dump, forum).
// NOTE: these are 7.0 RVAs. Current build is 7.2.0 -> verified SHIFTED, do not reuse raw.
// runtime address = ImageBase(0x140000000) + rva.  All RVAs fall inside the "il2cpp" section.
namespace gi7_0 {
    constexpr uintptr_t IMAGE_BASE = 0x140000000;

    // MoleMole EntityActor — Position
    constexpr uintptr_t EntityActor_GetPos                       = 0x1234CB30;
    constexpr uintptr_t EntityActor_GetPosX                      = 0x12352FB8;
    constexpr uintptr_t EntityActor_GetPosY                      = 0x12340278;
    constexpr uintptr_t EntityActor_GetPosZ                      = 0x12340B38;
    constexpr uintptr_t EntityActor_SetPosInternal               = 0x12351A58;
    constexpr uintptr_t EntityActor_SetPos                       = 0x1235D3A0;
    constexpr uintptr_t EntityActor_SetAbsolutePosition          = 0x1234DFCB;
    constexpr uintptr_t EntityActor_SyncPos                      = 0x1234AC6B;
    constexpr uintptr_t EntityActor_SetPosAndTurnTo              = 0x1234A8BB;
    constexpr uintptr_t EntityActor_GetRelativePosOnBornPlateformFast = 0x1235D84B;

    // Rotation
    constexpr uintptr_t EntityActor_GetRotation                  = 0x123532C0;
    constexpr uintptr_t EntityActor_SetRotation                  = 0x1235521B;
    constexpr uintptr_t EntityActor_GetEuler                    = 0x1234F3B0;
    constexpr uintptr_t EntityActor_SetEuler                    = 0x1234A8CB;
    constexpr uintptr_t EntityActor_GetForward                  = 0x1234CFE0;
    constexpr uintptr_t EntityActor_TurnTo                       = 0x1235B09B;
    constexpr uintptr_t EntityActor_TurnToAvatar                 = 0x1234D1A8;
    constexpr uintptr_t EntityActor_ForceTurnTo                  = 0x1235D2E7;

    // Movement
    constexpr uintptr_t EntityActor_WalkTo                        = 0x1235D1F0;

    // HP attribute pipeline (7.0)
    constexpr uintptr_t HP_PackedDispatchProbe                   = 0x16601BC0;
    constexpr uintptr_t HP_QueueDispatchingQueue                 = 0x1537C3D0;
    constexpr uintptr_t HP_QueueBridgeEnqueue                    = 0x1537E7B0;
    constexpr uintptr_t HP_QueueBridgeTryDequeue                 = 0x1537F3AD;
    constexpr uintptr_t HP_QueueBridgeDispatchProbe              = 0x1539FA40;
    constexpr uintptr_t HP_DispatchCallback                       = 0x1245FEB0;
    constexpr uintptr_t HP_PokeProbe                             = 0x1539D9D0;
    constexpr uintptr_t HP_ApplyAttribute                         = 0x1245F8AB;
    constexpr uintptr_t HP_ApplyEvent                             = 0x1246F3D0;
    constexpr uintptr_t HP_EntityConsumeReadProbe                 = 0x1246641B;
    constexpr uintptr_t HP_EntityAttributeOffset                  = 0x1244C03C;
    constexpr uintptr_t HP_EntityAttributeIDOffset                = 0x000002EC;
}
