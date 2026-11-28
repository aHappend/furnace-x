# The scaffold defines the clocks. Only the DDR mailbox's asynchronous
# synchronizer entry points are exempt; dual-clock RAMs carry the payload.
set furnace_ddr_scope {*furnace_ddr_mailbox:ddr_mailbox|}
foreach {furnace_launch furnace_capture} {
    request_q request_sync
    command_slot command_slot_sync
    acknowledge_q acknowledge_sync
    destination_idle_q idle_sync
    destination_available_q available_sync
    source_reset_q source_reset_sync
    source_reset_ack_q source_reset_ack_sync
    destination_reset_q destination_reset_sync
    destination_reset_ack_q destination_reset_ack_sync
} {
    set furnace_from [get_keepers "$furnace_ddr_scope$furnace_launch"]
    set furnace_to [get_keepers "$furnace_ddr_scope$furnace_capture\[0\]"]
    if {[get_collection_size $furnace_from] != 1 || [get_collection_size $furnace_to] != 1} {
        error "Furnace DDR mailbox synchronizer endpoints do not match $furnace_launch -> $furnace_capture"
    }
    set_false_path -from $furnace_from -to $furnace_to
    if {$furnace_launch eq "command_slot"} {
        # The slot is published one role cycle before the request. Bound
        # its routing by one DDR cycle to preserve the selector's head start.
        set furnace_ddr_clock [get_clocks -nowarn {
            DramUserInst|DIMM_0|gen_ddr4_dragontailpeak.gen_0.u_DDR_0|emif_0_core_usr_clk
        }]
        if {[get_collection_size $furnace_ddr_clock] != 1} {
            error "Furnace DDR mailbox cannot identify its user clock"
        }
        foreach_in_collection furnace_clock $furnace_ddr_clock {
            set_net_delay -max [get_clock_info -period $furnace_clock] \
                -from $furnace_from -to $furnace_to
        }
    }
}
set furnace_ddr_reset_pins [get_pins -compatibility_mode -nocase -nowarn {
    *furnace_ddr_mailbox:ddr_mailbox|ddr_release[*]|clrn
    *furnace_ddr_mailbox:ddr_mailbox|ddr_release[*]|prn
}]
if {[get_collection_size $furnace_ddr_reset_pins] > 0} {
    set_false_path -to $furnace_ddr_reset_pins
}
unset -nocomplain furnace_ddr_scope furnace_launch furnace_capture furnace_from furnace_to \
    furnace_ddr_reset_pins furnace_ddr_clock furnace_clock
