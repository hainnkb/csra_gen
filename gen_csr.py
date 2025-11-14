#!/usr/bin/env python3
"""
RISC-V CSR Test Generator - Modified version without bitstring dependency
Uses native Python int and bit operations instead
"""

import sys
import yaml
import argparse
import random
import copy

TEST_RESULT = 1
TEST_PASS = 0
TEST_FAIL = 1

# ============================================================================
# BitArray Replacement - Using native Python int
# ============================================================================

class BitValue:
    """Replacement for BitArray using Python int"""
    
    def __init__(self, value=0, length=32):
        self.length = length
        self.value = value & ((1 << length) - 1)  # Mask to length
    
    @classmethod
    def from_hex(cls, hex_str, length=32):
        """Create from hex string like '0xa5a5a5a5'"""
        if hex_str.startswith('0x'):
            hex_str = hex_str[2:]
        return cls(int(hex_str, 16), length)
    
    def __and__(self, other):
        """Bitwise AND"""
        result = BitValue(length=self.length)
        if isinstance(other, BitValue):
            result.value = self.value & other.value
        else:
            result.value = self.value & other
        return result
    
    def __or__(self, other):
        """Bitwise OR"""
        result = BitValue(length=self.length)
        if isinstance(other, BitValue):
            result.value = self.value | other.value
        else:
            result.value = self.value | other
        return result
    
    def __invert__(self):
        """Bitwise NOT"""
        result = BitValue(length=self.length)
        result.value = (~self.value) & ((1 << self.length) - 1)
        return result
    
    def slice(self, start, end):
        """Extract bits [start:end] (inclusive)"""
        num_bits = end - start + 1
        mask = (1 << num_bits) - 1
        extracted = (self.value >> start) & mask
        return BitValue(extracted, num_bits)
    
    def overwrite(self, new_val, pos):
        """Overwrite bits starting at position pos"""
        if isinstance(new_val, BitValue):
            val = new_val.value
            num_bits = new_val.length
        else:
            val = new_val
            num_bits = val.bit_length()
        
        # Clear bits at position
        mask = ((1 << num_bits) - 1) << pos
        self.value = (self.value & ~mask) | ((val << pos) & mask)
    
    def to_hex(self):
        """Convert to hex string"""
        hex_digits = (self.length + 3) // 4
        return "{:0{width}x}".format(self.value, width=hex_digits)
    
    def to_bin(self):
        """Convert to binary string"""
        return "{:0{width}b}".format(self.value, width=self.length)
    
    @property
    def uint(self):
        """Get unsigned int value"""
        return self.value
    
    @property
    def hex(self):
        """Get hex string"""
        return self.to_hex()
    
    @property
    def bin(self):
        """Get binary string"""
        return self.to_bin()
    
    def __getitem__(self, key):
        """Support slicing like bitarray[-5:]"""
        if isinstance(key, slice):
            start = key.start if key.start is not None else 0
            stop = key.stop if key.stop is not None else self.length
            if start < 0:
                start = self.length + start
            if stop < 0:
                stop = self.length + stop
            return self.slice(start, stop - 1)
        else:
            # Single bit access
            return (self.value >> key) & 1
    
    def append(self, other):
        """Append bits from another BitValue"""
        if isinstance(other, BitValue):
            self.value = (self.value << other.length) | other.value
            self.length += other.length
        else:
            raise TypeError("Can only append BitValue objects")
    
    def set(self, bit_val, pos):
        """Set bit at position to bit_val"""
        if bit_val:
            self.value |= (1 << pos)
        else:
            self.value &= ~(1 << pos)


# ============================================================================
# CSR Field Classes
# ============================================================================

class SimpleWriteCSRField:
    def __init__(self, mask_val, pos, read_only):
        self.mask = mask_val
        self.pos = pos  # (start, end) tuple
        self.read_only = read_only

    def write(self, new_field_val, csr_val):
        if not self.read_only:
            val_slice = new_field_val.slice(self.pos[0], self.pos[1])
            masked = self.mask & val_slice
            csr_val.overwrite(masked, self.pos[0])


class LegalizeWriteCSRField:
    def __init__(self, mask_val, pos, read_only, legalize_py):
        self.mask = mask_val
        self.pos = pos
        self.read_only = read_only
        self.legalize_py = legalize_py

    def write(self, new_field_val, csr_val):
        if not self.read_only:
            val_new_slice = new_field_val.slice(self.pos[0], self.pos[1])
            val_orig_slice = csr_val.slice(self.pos[0], self.pos[1])

            legal_val_new = self._legalize_val(val_new_slice.uint, val_orig_slice.uint)
            val_slice = BitValue(legal_val_new, self.pos[1] - self.pos[0] + 1)

            masked = self.mask & val_slice
            csr_val.overwrite(masked, self.pos[0])

    def _legalize_val(self, val_in, val_orig):
        legalize_globals = {
            'val_orig': val_orig,
            'val_in': val_in,
            'val_out': val_in
        }
        exec(self.legalize_py, legalize_globals)
        return legalize_globals['val_out']


# ============================================================================
# CSR Parsing and Operations
# ============================================================================

def get_csr_map(csr_file, xlen):
    """Parse CSR YAML file and create CSR map"""
    rv_string = "rv{}".format(xlen)
    csrs = {}
    
    with open(csr_file, "r") as f:
        csr_description = yaml.safe_load(f)
        
        for csr_dict in csr_description:
            csr_name = csr_dict.get("csr")
            csr_address = csr_dict.get("address")
            
            assert rv_string in csr_dict, \
                "The {} CSR must be configured for rv{}".format(csr_name, xlen)
            
            csr_value = BitValue(0, xlen)
            csr_write_fields = []
            csr_read_mask = BitValue(0, xlen)
            
            csr_field_list = csr_dict.get(rv_string)
            for csr_field_detail_dict in csr_field_list:
                field_type = csr_field_detail_dict.get("type")
                field_val = csr_field_detail_dict.get("reset_val")
                field_msb = csr_field_detail_dict.get("msb")
                field_lsb = csr_field_detail_dict.get("lsb")
                field_size = field_msb - field_lsb + 1
                
                if field_type != "WPRI":
                    val_bits = BitValue(field_val, field_size)
                    mask_bits = BitValue((1 << field_size) - 1, field_size)
                    
                    start_pos = xlen - 1 - field_msb
                    end_pos = xlen - 1 - field_lsb
                    
                    csr_read_mask.overwrite(mask_bits, start_pos)
                    csr_value.overwrite(val_bits, start_pos)
                    
                    read_only = True if field_type == "R" else False
                    
                    if field_type == "WARL" and 'warl_legalize' in csr_field_detail_dict:
                        csr_write_fields.append(LegalizeWriteCSRField(
                            mask_bits, (start_pos, end_pos), read_only,
                            csr_field_detail_dict['warl_legalize']))
                    else:
                        csr_write_fields.append(SimpleWriteCSRField(
                            mask_bits, (start_pos, end_pos), read_only))
            
            csrs[csr_name] = [csr_address, csr_value, csr_write_fields, csr_read_mask]
    
    return csrs


def get_rs1_val(iteration, xlen):
    """Generate test patterns for RS1"""
    if iteration == 0:
        # 0xa5a5a5a5...
        pattern = int('a5' * (xlen // 8), 16)
        return BitValue(pattern, xlen)
    elif iteration == 1:
        # 0x5a5a5a5a...
        pattern = int('5a' * (xlen // 8), 16)
        return BitValue(pattern, xlen)
    elif iteration == 2:
        # Random value
        val = BitValue(0, xlen)
        for i in range(xlen):
            bit = random.randint(0, 1)
            val.set(bit, i)
        return val


def csr_write(val, csr_val, csr_write_fields):
    """Perform CSR write operation"""
    for write_field in csr_write_fields:
        write_field.write(val, csr_val)


def csr_read(csr_val, csr_read_mask):
    """Perform CSR read operation"""
    return csr_val & csr_read_mask


def predict_csr_val(csr_op, rs1_val, csr_val, csr_write_fields, csr_read_mask):
    """Predict CSR value after operation (Golden Reference Model)"""
    zero = BitValue(0, csr_val.length - 5)
    prediction = csr_read(csr_val, csr_read_mask)
    
    if csr_op == 'csrrw':
        csr_write(rs1_val, csr_val, csr_write_fields)
    elif csr_op == 'csrrs':
        csr_write(rs1_val | prediction, csr_val, csr_write_fields)
    elif csr_op == 'csrrc':
        csr_write((~rs1_val) & prediction, csr_val, csr_write_fields)
    elif csr_op == 'csrrwi':
        zero.append(rs1_val[-5:])
        csr_write(zero, csr_val, csr_write_fields)
    elif csr_op == 'csrrsi':
        zero.append(rs1_val[-5:])
        csr_write(zero | prediction, csr_val, csr_write_fields)
    elif csr_op == 'csrrci':
        zero.append(rs1_val[-5:])
        csr_write((~zero) & prediction, csr_val, csr_write_fields)
    
    return "0x{}".format(prediction.hex)


# ============================================================================
# Assembly Generation
# ============================================================================

def gen_setup(test_file):
    """Generate test setup code"""
    test_file.write(".macro init\n")
    test_file.write(".endm\n")
    test_file.write(".section .text.init\n")
    test_file.write(".globl _start\n")
    test_file.write(".option norvc\n")
    test_file.write(".org 0x80\n")
    test_file.write("_start:\n")


def gen_csr_test_fail(test_file, end_addr):
    """Generate test failure code"""
    test_file.write("csr_fail:\n")
    test_file.write("\tli x1, {}\n".format(TEST_FAIL))
    test_file.write("\tslli x1, x1, 8\n")
    test_file.write("\taddi x1, x1, {}\n".format(TEST_RESULT))
    test_file.write("\tli x2, 0x{}\n".format(end_addr))
    test_file.write("\tsw x1, 0(x2)\n")
    test_file.write("\tj csr_fail\n")


def gen_csr_test_pass(test_file, end_addr):
    """Generate test pass code"""
    test_file.write("csr_pass:\n")
    test_file.write("\tli x1, {}\n".format(TEST_PASS))
    test_file.write("\tslli x1, x1, 8\n")
    test_file.write("\taddi x1, x1, {}\n".format(TEST_RESULT))
    test_file.write("\tli x2, 0x{}\n".format(end_addr))
    test_file.write("\tsw x1, 0(x2)\n")
    test_file.write("\tj csr_pass\n")


def gen_csr_instr(original_csr_map, csr_instructions, xlen,
                  iterations, out, end_signature_addr):
    """Main test generation function"""
    
    for iter_num in range(iterations):
        csr_map = copy.deepcopy(original_csr_map)
        source_reg, dest_reg = ["x{}".format(i) for i in 
                                random.sample(range(1, 16), 2)]
        csr_list = list(csr_map.keys())
        
        with open("{}/riscv_csr_test_{}.S".format(out, iter_num), "w") as test_file:
            gen_setup(test_file)
            
            for csr in csr_list:
                csr_address, csr_val, csr_write_fields, csr_read_mask = csr_map[csr]
                test_file.write("\t# {}\n".format(csr))
                
                for op in csr_instructions:
                    for i in range(3):
                        rand_rs1_val = get_rs1_val(i, xlen)
                        
                        first_li = ""
                        if op[-1] == "i":
                            # Immediate instruction
                            imm = rand_rs1_val[-5:]
                            csr_inst = "\t{} {}, {}, 0b{}\n".format(
                                op, dest_reg, csr_address, imm.bin)
                            
                            imm_val = BitValue(0, xlen - 5)
                            imm_val.append(imm)
                            predict_li = "\tli {}, {}\n".format(
                                source_reg,
                                predict_csr_val(op, imm_val, csr_val, 
                                              csr_write_fields, csr_read_mask))
                        else:
                            # Register instruction
                            first_li = "\tli {}, 0x{}\n".format(
                                source_reg, rand_rs1_val.hex)
                            csr_inst = "\t{} {}, {}, {}\n".format(
                                op, dest_reg, csr_address, source_reg)
                            predict_li = "\tli {}, {}\n".format(
                                source_reg,
                                predict_csr_val(op, rand_rs1_val, csr_val,
                                              csr_write_fields, csr_read_mask))
                        
                        branch_check = "\tbne {}, {}, csr_fail\n".format(
                            source_reg, dest_reg)
                        
                        test_file.write(first_li)
                        test_file.write(csr_inst)
                        test_file.write(predict_li)
                        test_file.write(branch_check)
                        
                        # Final check for last CSR operation
                        if (csr == csr_list[-1] and 
                            op == csr_instructions[-1] and i == 2):
                            final_csr_read = "\tcsrr {}, {}\n".format(
                                dest_reg, csr_address)
                            csrrs_read_mask = BitValue(0, xlen)
                            final_li = "\tli {}, {}\n".format(
                                source_reg,
                                predict_csr_val('csrrs', csrrs_read_mask, csr_val,
                                              csr_write_fields, csr_read_mask))
                            final_branch_check = "\tbne {}, {}, csr_fail\n".format(
                                source_reg, dest_reg)
                            
                            test_file.write(final_csr_read)
                            test_file.write(final_li)
                            test_file.write(final_branch_check)
            
            gen_csr_test_pass(test_file, end_signature_addr)
            gen_csr_test_fail(test_file, end_signature_addr)
        
        print("Generated: riscv_csr_test_{}.S".format(iter_num))


# ============================================================================
# Main
# ============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="RISC-V CSR Test Generator (No bitstring dependency)")
    parser.add_argument("--csr_file", type=str,
                        default="yaml/csr_template.yaml",
                        help="CSR YAML description file")
    parser.add_argument("--xlen", type=int, default=32,
                        help="ISA width (32/64/128)")
    parser.add_argument("--iterations", type=int, default=1,
                        help="Number of tests to generate")
    parser.add_argument("--out", type=str, default="./",
                        help="Output directory")
    parser.add_argument("--end_signature_addr", type=str, default="0",
                        help="End signature address")
    parser.add_argument("--seed", type=int, default=None,
                        help="Random seed for reproducibility")
    
    args = parser.parse_args()
    
    csr_ops = ['csrrw', 'csrrs', 'csrrc', 'csrrwi', 'csrrsi', 'csrrci']
    
    random.seed(args.seed)
    
    print("Generating CSR tests...")
    gen_csr_instr(get_csr_map(args.csr_file, args.xlen),
                  csr_ops, args.xlen, args.iterations, 
                  args.out, args.end_signature_addr)
    print("Done!")


if __name__ == "__main__":
    main()
